"""Stay agent."""

from __future__ import annotations

import datetime as dt

from ..llm import AgentResult, ToolInputError
from ..models import Objection, StayCounter, StayProposal, TripBrief
from ..tools import mock
from ..tools.specs import stay_tools
from .base import MAX_OPTIONS, AgentContext, call_agent, counter_validator, ranked_errors


def validator(ctx: AgentContext, brief: TripBrief, arrivals: list[dt.date]):
    """arrivals: arrival dates of the proposed outbound flights, rank 1 first."""

    def validate(proposal: StayProposal) -> list[str]:
        errors = []
        options = proposal.options
        if not options:
            if mock.search_stays(ctx.data, brief.destination, arrivals[0], brief.return_date, brief.travellers.total):
                errors.append(f"propose 1-{MAX_OPTIONS} stays")
            return errors
        if len(options) > MAX_OPTIONS:
            errors.append(f"at most {MAX_OPTIONS} options")
        errors += ranked_errors(options, "options")
        stay_ids = [o.option_id.partition("@")[0] for o in options]
        if len(set(stay_ids)) != len(stay_ids):
            errors.append("propose each stay once")
        for o in options:
            try:
                s = mock.get_stay(ctx.data, o.option_id)
            except ToolInputError as e:
                errors.append(str(e))
                continue
            if s.city != brief.destination:
                errors.append(f"{o.option_id} is not in {brief.destination}")
            if s.check_in not in arrivals or s.check_out != brief.return_date:
                errors.append(f"{o.option_id} must run from {arrivals[0]} to {brief.return_date}")
        return errors

    return validate


def changed(a: StayProposal, b: StayProposal) -> bool:
    key = lambda p: [(o.option_id.partition("@")[0], o.rank) for o in p.options]
    return key(a) != key(b)


def _dates(brief: TripBrief, arrivals: list[dt.date]) -> dict:
    return {"check_in": arrivals[0], "check_out": brief.return_date}


def propose(ctx: AgentContext, brief: TripBrief, arrivals: list[dt.date]) -> AgentResult:
    return call_agent(
        ctx, "stay", "propose", StayProposal, stay_tools(ctx.data), validator(ctx, brief, arrivals),
        brief=brief, stay_dates=_dates(brief, arrivals),
    )


def counter(
    ctx: AgentContext, brief: TripBrief, arrivals: list[dt.date], previous: StayProposal,
    open_objections: list[Objection], rejected: list[Objection],
) -> AgentResult:
    validate = counter_validator(open_objections, previous, validator(ctx, brief, arrivals), changed)
    return call_agent(
        ctx, "stay", "counter", StayCounter, stay_tools(ctx.data), validate,
        brief=brief, stay_dates=_dates(brief, arrivals), previous_proposal=previous,
        open_objections=open_objections, previously_rejected=rejected,
    )
