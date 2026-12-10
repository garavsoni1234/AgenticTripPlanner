"""Activity agent."""

from __future__ import annotations

from ..llm import AgentResult
from ..models import ActivityCounter, ActivityProposal, FlightOption, Objection, StayOption, TripBrief
from ..tools.specs import activity_tools
from .base import AgentContext, call_agent, counter_validator, ranked_errors


def validator(ctx: AgentContext, brief: TripBrief, arrival):
    def validate(proposal: ActivityProposal) -> list[str]:
        errors = []
        if not 1 <= len(proposal.plans) <= 2:
            errors.append("propose 1 or 2 plans")
        errors += ranked_errors(proposal.plans, "plans")
        if any(p.plan_id not in ("P1", "P2") for p in proposal.plans):
            errors.append("plan_id must be P1 or P2")
        for plan in proposal.plans:
            used = []
            for day in plan.days:
                if not arrival <= day.date <= brief.return_date:
                    errors.append(f"{plan.plan_id}: {day.date} is outside the trip")
                for item in day.items:
                    activity = ctx.data.activities.get(item.activity_id)
                    if activity is None or activity.city != brief.destination:
                        errors.append(f"{plan.plan_id}: unknown activity {item.activity_id}")
                    used.append(item.activity_id)
            if len(set(used)) != len(used):
                errors.append(f"{plan.plan_id}: do not repeat an activity")
        return errors

    return validate


def changed(a: ActivityProposal, b: ActivityProposal) -> bool:
    key = lambda p: [
        (x.plan_id, x.rank, [(d.date, [(i.activity_id, i.start) for i in d.items]) for d in x.days]) for x in p.plans
    ]
    return key(a) != key(b)


def _anchor(outbound: FlightOption | None, inbound: FlightOption | None, stay: StayOption | None) -> dict:
    return {"outbound": outbound, "inbound": inbound, "stay": stay}


def propose(ctx: AgentContext, brief: TripBrief, outbound, inbound, stay) -> AgentResult:
    arrival = outbound.arrive_date if outbound else brief.depart_date
    return call_agent(
        ctx, "activity", "propose", ActivityProposal, activity_tools(ctx.data), validator(ctx, brief, arrival),
        brief=brief, **_anchor(outbound, inbound, stay),
    )


def counter(
    ctx: AgentContext, brief: TripBrief, outbound, inbound, stay, previous: ActivityProposal,
    open_objections: list[Objection], rejected: list[Objection],
) -> AgentResult:
    # Plans may span the earliest possible arrival; code trims anything too early per candidate.
    arrival = brief.depart_date
    validate = counter_validator(open_objections, previous, validator(ctx, brief, arrival), changed)
    return call_agent(
        ctx, "activity", "counter", ActivityCounter, activity_tools(ctx.data), validate,
        brief=brief, previous_proposal=previous, open_objections=open_objections,
        previously_rejected=rejected, **_anchor(outbound, inbound, stay),
    )
