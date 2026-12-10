"""Flight agent."""

from __future__ import annotations

from ..llm import AgentResult, ToolInputError
from ..models import FlightCounter, FlightProposal, Objection, TripBrief
from ..tools import mock
from ..tools.specs import flight_tools
from .base import MAX_OPTIONS, AgentContext, call_agent, counter_validator, ranked_errors


def validator(ctx: AgentContext, brief: TripBrief):
    legs = {
        "outbound": (brief.origin, brief.destination, brief.depart_date),
        "inbound": (brief.destination, brief.origin, brief.return_date),
    }

    def validate(proposal: FlightProposal) -> list[str]:
        errors = []
        for name, (origin, destination, date) in legs.items():
            options = getattr(proposal, name)
            if not options:
                if mock.search_flights(ctx.data, origin, destination, date):
                    errors.append(f"{name}: propose 1-{MAX_OPTIONS} flights")
                continue
            if len(options) > MAX_OPTIONS:
                errors.append(f"{name}: at most {MAX_OPTIONS} options")
            errors += ranked_errors(options, name)
            for o in options:
                try:
                    f = mock.get_flight(ctx.data, o.option_id)
                except ToolInputError as e:
                    errors.append(f"{name}: {e}")
                    continue
                if f.depart_date != date:
                    errors.append(f"{name}: {o.option_id} must depart on {date}")
                if f.origin not in ctx.data.airports_of(origin) or f.destination not in ctx.data.airports_of(destination):
                    errors.append(f"{name}: {o.option_id} is not {origin} to {destination}")
        return errors

    return validate


def changed(a: FlightProposal, b: FlightProposal) -> bool:
    key = lambda p: [[(o.option_id, o.rank) for o in leg] for leg in (p.outbound, p.inbound)]
    return key(a) != key(b)


def propose(ctx: AgentContext, brief: TripBrief) -> AgentResult:
    return call_agent(ctx, "flight", "propose", FlightProposal, flight_tools(ctx.data), validator(ctx, brief), brief=brief)


def counter(
    ctx: AgentContext, brief: TripBrief, previous: FlightProposal,
    open_objections: list[Objection], rejected: list[Objection],
) -> AgentResult:
    validate = counter_validator(open_objections, previous, validator(ctx, brief), changed)
    return call_agent(
        ctx, "flight", "counter", FlightCounter, flight_tools(ctx.data), validate,
        brief=brief, previous_proposal=previous, open_objections=open_objections,
        previously_rejected=rejected,
    )
