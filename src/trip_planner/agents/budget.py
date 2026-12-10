"""Budget agent. Deterministic: no model calls (SPEC section 6.4)."""

from __future__ import annotations

from ..constraints import rule_status
from ..data import MockData
from ..models import AgentName, Candidate, ConstraintKind, Objection, Severity, TripBrief
from ..tools import mock


def money(cents: int) -> str:
    return f"${(cents + 50) // 100:,}"


def _cheapest_flights(brief: TripBrief, data: MockData) -> tuple[int, str] | None:
    total, ids = 0, []
    kinds = (ConstraintKind.earliest_departure, ConstraintKind.latest_arrival, ConstraintKind.max_stops)
    for leg, origin, destination, date in (
        ("outbound", brief.origin, brief.destination, brief.depart_date),
        ("return", brief.destination, brief.origin, brief.return_date),
    ):
        for f in mock.search_flights(data, origin, destination, date):  # sorted by fare
            legs = (f, None) if leg == "outbound" else (None, f)
            if all(rule_status(c, *legs, None, [], data) == "pass" for c in brief.hard if c.kind in kinds):
                total += f.fare_cents_per_person * brief.travellers.total
                ids.append(f.id)
                break
        else:
            return None
    return total, "+".join(ids)


def _cheapest_stay(brief: TripBrief, data: MockData, check_in) -> tuple[int, str] | None:
    kinds = (
        ConstraintKind.stay_feature, ConstraintKind.stay_type, ConstraintKind.max_minutes_to_center,
        ConstraintKind.min_stay_rating, ConstraintKind.accessibility,
    )
    options = mock.search_stays(data, brief.destination, check_in, brief.return_date, brief.travellers.total)
    for s in options:  # sorted by total price
        if all(rule_status(c, None, None, s, [], data) == "pass" for c in brief.hard if c.kind in kinds):
            return sum(s.nightly_cents) * s.rooms, s.id
    return None


def _cheapest_activities(brief: TripBrief, data: MockData) -> tuple[int, str]:
    total, ids = 0, []
    for c in brief.hard:
        if c.kind == ConstraintKind.must_include_activity:
            matching = [
                a for a in mock.search_activities(data, brief.destination)
                if a.id == c.tag or c.tag in a.tags
            ]
            if matching:
                total += matching[0].price_cents_per_person * brief.travellers.total
                ids.append(matching[0].id)
    return total, "+".join(ids)


def budget_objections(
    brief: TripBrief, data: MockData, candidates: list[Candidate], round_: int, start: int
) -> tuple[list[Objection], bool]:
    """Objections if nothing fits the budget. Second value: True if savings cannot close the gap."""
    if not candidates or any(c.cost.total_cents <= brief.budget_cents for c in candidates):
        return [], False
    cheapest = min(candidates, key=lambda c: (c.cost.total_cents, c.id))
    overage = cheapest.cost.total_cents - brief.budget_cents

    options = []
    for agent, current, best, target in (
        ("flight", cheapest.cost.flights_cents, _cheapest_flights(brief, data), cheapest.outbound.id),
        ("stay", cheapest.cost.stay_cents, _cheapest_stay(brief, data, cheapest.outbound.arrive_date), cheapest.stay.id),
        ("activity", cheapest.cost.activities_cents, _cheapest_activities(brief, data), cheapest.plan.plan_id),
    ):
        if best is not None and current - best[0] > 0:
            options.append((current - best[0], agent, best[1], target))
    options.sort(key=lambda o: (-o[0], o[1]))

    objections, saved = [], 0
    for savings, agent, cheapest_id, target in options:
        objections.append(
            Objection(
                id=f"o{round_}-{start + len(objections)}",
                round=round_,
                source=AgentName.budget,
                severity=Severity.hard,
                target_agent=agent,
                target_option_id=target,
                constraint_ref="H-BUDGET",
                message=f"The cheapest plan is {money(overage)} over budget. Cheaper {agent} options could save up to {money(savings)}.",
                evidence={
                    "overage_cents": overage,
                    "potential_savings_cents": savings,
                    "cheapest_available_id": cheapest_id,
                },
            )
        )
        saved += savings
        if saved >= overage:
            break
    return objections, sum(o[0] for o in options) < overage
