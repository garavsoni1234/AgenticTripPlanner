"""The negotiation loop (SPEC section 6). Deterministic: no model calls of its own."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from . import constraints, scoring
from .agents import activity as activity_agent
from .agents import base
from .agents import budget as budget_agent
from .agents import flight as flight_agent
from .agents import stay as stay_agent
from .config import Config
from .data import MockData
from .db import ItineraryRepo, RunRepo, TripRepo
from .ids import new_id
from .plain import plain
from .llm import (
    AgentOutputError,
    AgentRefusalError,
    CostLimitReached,
    LLMClient,
    RunBudget,
)
from .models import (
    AgentName,
    Candidate,
    Collision,
    Compromise,
    CompromiseSource,
    ConstraintKind,
    Decision,
    Itinerary,
    NegotiationResult,
    Objection,
    ObjectionStatus,
    Outcome,
    RelaxOption,
    Severity,
    TripBrief,
)
from .tools import mock
from .tools.specs import activity_tools, flight_tools, stay_tools

log = logging.getLogger("trip_planner.coordinator")
SPECIALISTS = ("flight", "stay", "activity")
Progress = Callable[[str], None]


@dataclass
class Deps:
    config: Config
    data: MockData
    db: sqlite3.Connection
    llm: LLMClient
    today: dt.date
    ids: Callable[[str], str] = new_id


def negotiate(trip_id: str, brief: TripBrief, deps: Deps, progress: Progress | None = None) -> NegotiationResult:
    return _Negotiation(trip_id, brief, deps, progress or (lambda _: None)).run()


class _Negotiation:
    def __init__(self, trip_id: str, brief: TripBrief, deps: Deps, progress: Progress):
        self.trip_id, self.brief, self.deps, self.progress = trip_id, brief, deps, progress
        self.data = deps.data
        self.settings = deps.config.negotiation
        self.budget = RunBudget.from_config(deps.config)
        self.ctx = base.AgentContext(deps.llm, deps.config, deps.data, self.budget)
        self.runs = RunRepo(deps.db)
        self.proposals: dict = {}
        self.objections: list[Objection] = []
        self.changes: list[dict] = []
        self.pool: list[Candidate] = []
        self.round = 0
        self.run_id = ""

    # --- bookkeeping ---

    def event(self, phase: str, agent: str, kind: str, payload) -> None:
        self.runs.add_event(self.run_id, self.round, phase, agent, kind, payload)

    def log_call(self, agent: str, call: str, result) -> None:
        self.event("llm", agent, "llm_call", {
            "agent": agent, "call": call, "model_requested": result.model_requested,
            "model_served": result.model_served, "request_ids": result.request_ids,
            "input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens,
            "stop_reason": result.stop_reason, "attempt": result.attempts,
        })

    def agent_failed(self, agent: str, call: str, error: Exception) -> None:
        self.event("error", agent, "error", {"call": call, "error": str(error)})

    def new_objections(self) -> int:
        return sum(1 for o in self.objections if o.round == self.round)

    # --- run ---

    def run(self) -> NegotiationResult:
        config_json = json.dumps(self.deps.config.model_dump(mode="json"))
        self.run_id = self.runs.start(self.trip_id, self.brief, config_json, self.deps.ids("r"))
        try:
            outcome = self._rounds()
        except CostLimitReached as e:
            self.event("error", "coordinator", "error", {"error": str(e)})
            return self._finish(Outcome.cost_limit, f"Stopped early: {e}.")
        except KeyboardInterrupt:
            self._abort("interrupted")
            raise
        except Exception as e:  # recorded, then re-raised for the CLI to report
            self._abort(str(e))
            raise
        return self._finish(outcome)

    def _abort(self, error: str) -> None:
        self.event("error", "coordinator", "error", {"error": error})
        self.runs.finish(self.run_id, Outcome.error, self.round, self.budget.usage, error)

    def _rounds(self) -> Outcome:
        last = self.settings.max_rounds
        for self.round in range(1, last + 1):
            self.progress(f"Round {self.round}: {'proposing' if self.round == 1 else 'revising'}")
            if self.round == 1:
                self._propose()
            elif not self._counter():
                return Outcome.stalemate

            pool, scored, selected = self._evaluate()
            self.pool = pool
            feasible_trips = len({scoring.trip_key(c) for c in pool if c.feasible})
            enough = feasible_trips >= self.settings.min_options
            before = len(self.objections)
            if not enough:
                self._code_objections(pool)
            if self.round < last:
                self.progress(f"Round {self.round}: critiquing")
                self._critique(pool, selected, enough)
            self._supersede()
            fresh = len(self.objections) - before
            self.event("settle", "coordinator", "decision",
                       {"feasible_options": feasible_trips, "new_objections": fresh})
            # The last round has no critique, so a late revision cannot count as settled.
            unreviewed = self.round == last and self.round > 1
            if enough and fresh == 0 and not unreviewed:
                return Outcome.settled
        return Outcome.max_rounds

    # --- step 1: propose and counter ---

    def _rank1(self, items):
        return min(items, key=lambda o: o.rank).option_id if items else None

    def _anchors(self):
        """Rank-1 flights and stay, resolved, for the Activity agent."""
        flights, stays = self.proposals["flight"], self.proposals["stay"]
        out_id, in_id, stay_id = (
            self._rank1(flights.outbound), self._rank1(flights.inbound), self._rank1(stays.options))
        outbound = mock.get_flight(self.data, out_id) if out_id else None
        inbound = mock.get_flight(self.data, in_id) if in_id else None
        stay = mock.get_stay(self.data, stay_id, self.brief.travellers.total) if stay_id else None
        return outbound, inbound, stay

    def _arrivals(self) -> list[dt.date]:
        ordered = sorted(self.proposals["flight"].outbound, key=lambda o: o.rank)
        dates = [mock.get_flight(self.data, o.option_id).arrive_date for o in ordered]
        return list(dict.fromkeys(dates)) or [self.brief.depart_date]

    def _propose(self) -> None:
        result = flight_agent.propose(self.ctx, self.brief)
        self._store("flight", "propose", result, result.output)
        result = stay_agent.propose(self.ctx, self.brief, self._arrivals())
        self._store("stay", "propose", result, result.output)
        result = activity_agent.propose(self.ctx, self.brief, *self._anchors())
        self._store("activity", "propose", result, result.output)

    def _store(self, agent: str, call: str, result, proposal) -> None:
        self.log_call(agent, call, result)
        self.proposals[agent] = proposal
        self.event(call, agent, "proposal", proposal.model_dump(mode="json"))

    def _counter(self) -> bool:
        """Returns False if no proposal changed."""
        any_changed = False
        modules = {"flight": flight_agent, "stay": stay_agent, "activity": activity_agent}
        for agent in SPECIALISTS:
            open_ = [o for o in self.objections if o.status == ObjectionStatus.open and o.target_agent == agent]
            if not open_:
                continue
            rejected = [o for o in self.objections if o.status == ObjectionStatus.rejected and o.target_agent == agent]
            previous = self.proposals[agent]
            try:
                if agent == "flight":
                    result = flight_agent.counter(self.ctx, self.brief, previous, open_, rejected)
                elif agent == "stay":
                    result = stay_agent.counter(self.ctx, self.brief, self._arrivals(), previous, open_, rejected)
                else:
                    result = activity_agent.counter(
                        self.ctx, self.brief, *self._anchors(), previous, open_, rejected)
            except (AgentRefusalError, AgentOutputError) as e:
                self.agent_failed(agent, "counter", e)
                for o in open_:
                    o.status = ObjectionStatus.rejected
                    self.event("counter", agent, "response",
                               {"objection_id": o.id, "decision": "reject", "reason": "agent unavailable"})
                continue
            self.log_call(agent, "counter", result)
            proposal = result.output.proposal
            decisions = {r.objection_id: r for r in result.output.responses}
            for o in open_:
                response = decisions[o.id]
                accepted = response.decision == Decision.accept
                o.status = ObjectionStatus.accepted if accepted else ObjectionStatus.rejected
                if accepted:
                    self._record_change(agent, o, previous, proposal)
                self.event("counter", agent, "response", {
                    **response.model_dump(mode="json"), "new_rank1": self._describe(agent, proposal)})
            if modules[agent].changed(previous, proposal):
                any_changed = True
            self.proposals[agent] = proposal
            self.event("counter", agent, "proposal", proposal.model_dump(mode="json"))
        return any_changed

    def _describe(self, agent: str, proposal) -> str | None:
        if agent == "flight":
            return f"{self._rank1(proposal.outbound)} / {self._rank1(proposal.inbound)}"
        if agent == "stay":
            return self._rank1(proposal.options)
        return min(proposal.plans, key=lambda p: p.rank).plan_id if proposal.plans else None

    def _record_change(self, agent: str, objection: Objection, previous, proposal) -> None:
        old = new = objection.target_option_id
        if agent == "flight" and old:
            for leg in ("outbound", "inbound"):
                if any(o.option_id == old for o in getattr(previous, leg)):
                    new = self._rank1(getattr(proposal, leg))
        elif agent == "stay":
            old = (old or self._rank1(previous.options) or "").partition("@")[0]
            new = (self._rank1(proposal.options) or "").partition("@")[0]
        self.changes.append({"agent": agent, "old": old, "new": new, "reason": plain(objection.message, self.data)})

    # --- steps 2 and 3: assemble, check, score ---

    def _assemble(self) -> list[Candidate]:
        def top(options, k):
            return [o.option_id for o in sorted(options, key=lambda o: o.rank)[:k]]

        flights, stays = self.proposals["flight"], self.proposals["stay"]
        plans = self.proposals["activity"].plans
        outbound = [mock.get_flight(self.data, i) for i in top(flights.outbound, self.settings.k_out)]
        inbound = [mock.get_flight(self.data, i) for i in top(flights.inbound, self.settings.k_in)]
        stay_ids = [i.partition("@")[0] for i in top(stays.options, self.settings.k_stay)]
        return [
            constraints.evaluate(self.brief, self.data, o, i, s, p)
            for o, i, s, p in itertools.product(outbound, inbound, stay_ids, plans)
        ]

    def _score(self, pool):
        return scoring.score_pool(pool, self.brief, self.data, self.settings.criteria_weight)

    def _evaluate(self):
        pool = self._assemble()
        self.event("assemble", "coordinator", "decision", {"candidates": len(pool)})
        scored = self._score([c for c in pool if c.feasible])
        selected = [c for _, c in scoring.select(scored, self.brief, self.settings.options_to_present)]
        counts: dict[str, int] = {}
        for c in pool:
            for cid in {v.constraint_id for v in c.violations}:
                counts[cid] = counts.get(cid, 0) + 1
        self.event("check", "checker", "violation_summary", {
            "candidates": len(pool), "feasible": len(scored), "violations": counts,
            "selected": [c.id for c in selected],
        })
        return pool, scored, selected

    # --- steps 4 and 5: objections ---

    def _add_objection(self, objection: Objection, phase: str) -> None:
        self.objections.append(objection)
        self.event(phase, str(objection.source), "objection", objection.model_dump(mode="json"))

    def _code_objections(self, pool: list[Candidate]) -> None:
        infeasible = [c for c in pool if not c.feasible]
        worst = sorted(self._score(infeasible), key=lambda c: (-c.score.criteria_score, c.id))[:3]
        seen = set()
        for candidate in worst:
            for v in candidate.violations:
                if v.constraint_id == "H-BUDGET":
                    continue
                agent = str(v.target_agent)
                key = (v.constraint_id, base.option_key(agent, v.target_option_id or ""))
                if key in seen:
                    continue
                seen.add(key)
                self._add_objection(Objection(
                    id=f"o{self.round}-{self.new_objections() + 1}", round=self.round, source=AgentName.checker,
                    severity=Severity.hard, target_agent=v.target_agent, target_option_id=v.target_option_id,
                    constraint_ref=v.constraint_id, message=v.message[:300], evidence=v.evidence,
                ), "objection")
        found, _ = budget_agent.budget_objections(
            self.brief, self.data, pool, self.round, self.new_objections() + 1)
        for objection in found:
            self._add_objection(objection, "objection")

    def _proposed(self) -> dict[str, set[str]]:
        flights = self.proposals["flight"]
        return {
            "flight": {o.option_id for o in flights.outbound + flights.inbound},
            "stay": {o.option_id for o in self.proposals["stay"].options},
            "activity": {p.plan_id for p in self.proposals["activity"].plans},
        }

    def _critique(self, pool, selected, enough: bool) -> None:
        shown = selected
        if not enough:
            shown = sorted(self._score(pool), key=lambda c: (-c.score.criteria_score, c.id))[:3]
        if not shown:
            return
        proposed = self._proposed()
        tools = {
            "flight": flight_tools(self.data),
            "stay": stay_tools(self.data),
            "activity": activity_tools(self.data),
        }

        def key(source, target, option, ref, criterion):
            return (source, base.option_key(target, option or ""), ref or criterion)

        for agent in SPECIALISTS:
            try:
                result = base.critique(self.ctx, agent, self.brief, shown, proposed, tools[agent])
            except (AgentRefusalError, AgentOutputError) as e:
                self.agent_failed(agent, "critique", e)
                continue
            self.log_call(agent, "critique", result)
            rejected = {
                key(str(o.source), str(o.target_agent), o.target_option_id, o.constraint_ref, o.criterion)
                for o in self.objections if o.status == ObjectionStatus.rejected
            }
            for draft in result.output.objections:
                if key(agent, str(draft.target_agent), draft.target_option_id,
                       draft.constraint_ref, draft.criterion) in rejected:
                    continue
                objection = base.to_objection(draft, agent, self.round, self.new_objections() + 1)
                self._add_objection(objection, "critique")

    def _supersede(self) -> None:
        proposed = self._proposed()
        for o in self.objections:
            if o.status == ObjectionStatus.open and o.target_option_id and o.round < self.round:
                agent = str(o.target_agent)
                if base.option_key(agent, o.target_option_id) not in {
                        base.option_key(agent, i) for i in proposed[agent]}:
                    o.status = ObjectionStatus.superseded

    # --- finishing ---

    def _finish(self, outcome: Outcome, message: str = "") -> NegotiationResult:
        rounds = self.round
        scored = self._score([c for c in self.pool if c.feasible]) if self.pool else []
        itineraries = self._itineraries(scored)
        collisions: list[Collision] = []
        if not itineraries and outcome != Outcome.cost_limit:
            outcome = Outcome.no_feasible
            collisions = self._collisions()
            message = "No plan meets every hard requirement."
        elif len(itineraries) == 1:
            message = (message + " " if message else "") + (
                "Only one option is shown: no other combination of flights and stay met every requirement.")
        usage = self.budget.usage
        ItineraryRepo(self.deps.db).save_many(self.run_id, self.trip_id, itineraries)
        self.event("settle", "coordinator", "decision", {"outcome": outcome})
        self.runs.finish(self.run_id, outcome, rounds, usage)
        trips = TripRepo(self.deps.db)
        if itineraries or outcome == Outcome.no_feasible:
            trips.clear_choice(self.trip_id)
            trips.set_status(self.trip_id, "planned" if itineraries else "no_feasible")
        return NegotiationResult(
            run_id=self.run_id, outcome=outcome, rounds=rounds, itineraries=itineraries,
            collisions=collisions, message=message, usage=usage,
        )

    def _name(self, agent: str, option: str) -> str:
        if agent == "stay" and option in self.data.stays:
            return self.data.stays[option].name
        if agent == "flight":
            try:
                f = mock.get_flight(self.data, option)
                return f"{f.carrier} {'/'.join(f.flight_numbers)}"
            except Exception:
                return option
        return f"plan {option}"

    def _negotiation_compromises(self, c: Candidate) -> list[Compromise]:
        out = []
        seen = set()
        in_use = {"flight": {c.outbound.id, c.inbound.id}, "stay": {c.stay.stay_id}, "activity": {c.plan.plan_id}}
        for change in self.changes:
            agent, old, new = change["agent"], change["old"], change["new"]
            if new not in in_use[agent] or (agent != "activity" and old == new) or (agent, old, new) in seen:
                continue
            seen.add((agent, old, new))
            if agent == "activity":
                text = f"Activity changed plan {new}: {change['reason']}"
            else:
                text = f"{agent.title()} changed {self._name(agent, old)} to {self._name(agent, new)}: {change['reason']}"
            delta_cents = delta_minutes = None
            if agent == "stay" and old in self.data.stays:
                before = mock.stay_option(
                    self.data.stays[old], c.stay.check_in, c.stay.check_out, self.brief.travellers.total)
                delta_cents = sum(c.stay.nightly_cents) * c.stay.rooms - sum(before.nightly_cents) * before.rooms
                delta_minutes = c.stay.minutes_to_center - before.minutes_to_center
                if delta_minutes > 0 and delta_cents < 0:
                    text = f"Chose a {delta_minutes}-minute-farther hotel to save {scoring.money(delta_cents)}."
            out.append(Compromise(text=text, delta_cents=delta_cents, delta_minutes=delta_minutes,
                                  source=CompromiseSource.negotiation))
        return out

    def _itineraries(self, scored: list[Candidate]) -> list[Itinerary]:
        selected = scoring.select(scored, self.brief, self.settings.options_to_present)
        out = []
        for index, (label, c) in enumerate(selected):
            letter = "ABC"[index]
            compromises = []
            if index:
                compromises += scoring.selection_compromises(letter, label, c, selected[0][1], self.brief)
            compromises += self._negotiation_compromises(c)
            extra, not_checked = scoring.preference_compromises(c, self.brief, self.data)
            out.append(Itinerary(
                id=self.deps.ids("i"), letter=letter, label=label, candidate=c,
                compromises=compromises + extra, not_checked=not_checked,
                source_note=self.data.source_note,
            ))
        return out

    def _collisions(self) -> list[Collision]:
        if not self.pool:
            missing = []
            if self.proposals:
                flights = self.proposals["flight"]
                if not flights.outbound or not flights.inbound:
                    missing.append("flights on those dates")
                if not self.proposals["stay"].options:
                    missing.append("places to stay for those nights")
            what = " or ".join(missing) or "options"
            return [Collision(constraint_ids=["H-DATES"], explanation=f"The data has no {what}.")]
        scored = {c.id: c.score.criteria_score for c in self._score(self.pool)}
        violated = [({v.constraint_id for v in c.violations}, c) for c in self.pool]
        smallest = min(len(v) for v, _ in violated)
        groups: dict[frozenset, list[Candidate]] = {}
        for ids, c in violated:
            if len(ids) == smallest:
                groups.setdefault(frozenset(ids), []).append(c)
        ordered = sorted(groups.items(), key=lambda g: (-max(scored[c.id] for c in g[1]), sorted(g[0])))[:3]
        _, shortfall = budget_agent.budget_objections(self.brief, self.data, self.pool, self.round, 1)
        return [self._collision(sorted(ids), members, shortfall) for ids, members in ordered]

    def _collision(self, ids: list[str], members: list[Candidate], shortfall: bool) -> Collision:
        labels = {c.id: c for c in self.brief.hard}
        cheapest = min(members, key=lambda c: (c.cost.total_cents, c.id))
        parts, relax = [], []
        for cid in ids:
            if cid == "H-BUDGET":
                over = cheapest.cost.total_cents - self.brief.budget_cents
                parts.append(
                    f"the cheapest such plan is {scoring.money(cheapest.cost.total_cents)}, "
                    f"{scoring.money(over)} over your {scoring.money(self.brief.budget_cents)} budget")
                if shortfall:
                    parts.append("even the cheapest options in the data would not close the gap")
                only = [c for c in self.pool if {v.constraint_id for v in c.violations} == {"H-BUDGET"}]
                lowest = min(c.cost.total_cents for c in (only or self.pool))
                target = -(-lowest // 1000) * 1000
                relax.append(RelaxOption(key=cid, description=f"Raise budget to {scoring.money(target)}",
                                         patch={"budget_cents": target}))
            elif cid in labels:
                c = labels[cid]
                parts.append(f"'{c.label}' cannot be met")
                option = self._relax(c)
                if option:
                    relax.append(option)
            else:
                message = next(v.message for v in cheapest.violations if v.constraint_id == cid)
                parts.append(message.rstrip("."))
        text = "; ".join(parts)
        return Collision(constraint_ids=ids, explanation=text[:1].upper() + text[1:] + ".", relax_options=relax)

    def _relax(self, c) -> RelaxOption | None:
        kind = c.kind
        if kind == ConstraintKind.accessibility:
            return None
        if kind == ConstraintKind.max_stops:
            number = int(c.number) + 1
            return RelaxOption(key=c.id, description=f"Allow up to {number} stop(s)",
                               patch={"set_number": [c.id, number]})
        if kind in (ConstraintKind.earliest_departure, ConstraintKind.latest_arrival):
            failing = [x for x in self.pool if {v.constraint_id for v in x.violations} == {c.id}]
            failing = failing or [x for x in self.pool if any(v.constraint_id == c.id for v in x.violations)]
            earliest = kind == ConstraintKind.earliest_departure
            values = []
            for x in failing:
                legs = [f for f, leg in ((x.outbound, "outbound"), (x.inbound, "return"))
                        if c.leg in (leg, "both")]
                times = [f.depart_time if earliest else f.arrive_time for f in legs]
                values.append(min(times) if earliest else max(times))
            if not values:
                return None
            value = max(values) if earliest else min(values)
            what = "departures from" if earliest else "arrivals up to"
            return RelaxOption(key=c.id, description=f"Allow {what} {value}", patch={"set_time": [c.id, value]})
        if kind == ConstraintKind.must_include_activity:
            return RelaxOption(key=c.id, description=f"Drop the requirement '{c.label}'",
                               patch={"remove_hard": c.id})
        return RelaxOption(key=c.id, description=f"Make '{c.label}' a preference instead of a requirement",
                           patch={"move_to_soft": c.id})


def apply_patch(brief: TripBrief, patch: dict) -> TripBrief:
    """Return a new, re-validated brief with a relax option applied."""
    values = brief.model_dump()
    hard, soft = values["hard"], values["soft"]
    for key, value in patch.items():
        if key == "budget_cents":
            values["budget_cents"] = value
        elif key in ("set_number", "set_time"):
            cid, new = value
            target = next(c for c in hard if c["id"] == cid)
            target["number" if key == "set_number" else "time"] = new
            target["label"] = (
                f"At most {new} stop(s)" if key == "set_number"
                else f"{'Departures from' if target['kind'] == 'earliest_departure' else 'Arrivals up to'} {new}")
        elif key == "remove_hard":
            values["hard"] = [c for c in hard if c["id"] != value]
        elif key == "move_to_soft":
            moved = next(c for c in hard if c["id"] == value)
            values["hard"] = [c for c in hard if c["id"] != value]
            values["soft"] = soft + [moved]
        else:
            raise ValueError(f"unknown patch key {key}")
    return TripBrief.model_validate(values)


__all__ = ["Deps", "apply_patch", "negotiate"]
