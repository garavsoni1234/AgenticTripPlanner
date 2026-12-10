"""Shared agent plumbing: payloads, calls, and common validation."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from importlib import resources

from pydantic import BaseModel

from ..config import Config
from ..data import MockData
from ..llm import AgentResult, LLMClient, RunBudget, ToolSpec
from ..models import (
    AgentName,
    Candidate,
    CritiqueOutput,
    Decision,
    Objection,
    ObjectionDraft,
    ObjectionResponse,
    Severity,
    TripBrief,
)

MAX_OBJECTIONS = 3
MAX_OPTIONS = 5


@dataclass
class AgentContext:
    llm: LLMClient
    config: Config
    data: MockData
    budget: RunBudget


def _default(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    raise TypeError(f"not serialisable: {value!r}")


def build_payload(**fields) -> str:
    """Byte-identical for identical input, which keeps prompt caching effective."""
    return json.dumps(fields, default=_default, sort_keys=True, ensure_ascii=False)


def system_prompt(agent: str) -> str:
    return resources.files("trip_planner").joinpath("prompts", f"{agent}.md").read_text(encoding="utf-8")


def call_agent(
    ctx: AgentContext, agent: str, call: str, output_model, tools: list[ToolSpec], validate, **payload
) -> AgentResult:
    return ctx.llm.run(
        agent=AgentName(agent),
        call=call,
        system=system_prompt(agent),
        user=build_payload(call=call, **payload),
        output_model=output_model,
        tools=tools,
        validate=validate,
        budget=ctx.budget,
    )


def to_objection(draft: ObjectionDraft, source: str, round_: int, number: int) -> Objection:
    return Objection(
        id=f"o{round_}-{number}",
        round=round_,
        source=AgentName(source),
        severity=Severity.soft,
        **draft.model_dump(),
    )


def option_key(agent: str, option_id: str) -> str:
    """Stay options are the same stay whatever the dates."""
    return option_id.partition("@")[0] if agent == "stay" else option_id


def ranked_errors(items, name: str) -> list[str]:
    errors = []
    if sorted(i.rank for i in items) != list(range(1, len(items) + 1)):
        errors.append(f"{name}: ranks must be 1..{len(items)} without gaps")
    ids = [getattr(i, "option_id", getattr(i, "plan_id", None)) for i in items]
    if len(set(ids)) != len(ids):
        errors.append(f"{name}: duplicate ids")
    return errors


def critique_validator(source: str, proposed: dict[str, set[str]]):
    def validate(output: CritiqueOutput) -> list[str]:
        errors = []
        if len(output.objections) > MAX_OBJECTIONS:
            errors.append(f"at most {MAX_OBJECTIONS} objections")
        for o in output.objections:
            target = str(o.target_agent)
            if target == source:
                errors.append("do not object to your own options")
            elif option_key(target, o.target_option_id) not in {option_key(target, i) for i in proposed[target]}:
                errors.append(f"{o.target_option_id} is not currently proposed by {target}")
        return errors

    return validate


def counter_validator(open_objections: list[Objection], previous: BaseModel, proposal_validator, changed):
    def validate(output) -> list[str]:
        errors = []
        wanted = sorted(o.id for o in open_objections)
        got = sorted(r.objection_id for r in output.responses)
        if got != wanted:
            errors.append(f"respond exactly once to each of: {', '.join(wanted)}")
        accepted = any(r.decision == Decision.accept for r in output.responses)
        if accepted and not changed(previous, output.proposal):
            errors.append("you accepted an objection but did not change your proposal")
        return errors + proposal_validator(output.proposal)

    return validate


def critique_payload(candidates: list[Candidate]) -> list[dict]:
    return [
        {
            "outbound": c.outbound,
            "inbound": c.inbound,
            "stay": c.stay,
            "plan": c.plan,
            "total_cents": c.cost.total_cents,
            "budget_cents": c.cost.budget_cents,
            "violations": [v.message for v in c.violations],
        }
        for c in candidates
    ]


def critique(
    ctx: AgentContext, agent: str, brief: TripBrief, candidates: list[Candidate],
    proposed: dict[str, set[str]], tools: list[ToolSpec],
) -> AgentResult:
    return call_agent(
        ctx, agent, "critique", CritiqueOutput, tools, critique_validator(agent, proposed),
        brief=brief, candidates=critique_payload(candidates),
        proposed_option_ids={k: sorted(v) for k, v in proposed.items()},
    )


__all__ = [
    "AgentContext", "Decision", "ObjectionResponse", "call_agent", "counter_validator", "critique",
    "ranked_errors", "to_objection", "option_key", "MAX_OPTIONS",
]
