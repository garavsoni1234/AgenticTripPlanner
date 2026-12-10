"""Builders for scripted agent outputs."""

from trip_planner.models import (
    ActivityCounter, ActivityPlan, ActivityProposal, CritiqueOutput, DayPlan, FlightCounter,
    FlightProposal, ObjectionDraft, ObjectionResponse, PlannedItem, RankedOption, StayCounter, StayProposal,
)

OUT, BACK = "2027-05-10", "2027-05-15"


def ranked(ids):
    return [RankedOption(option_id=i, rank=n) for n, i in enumerate(ids, 1)]


def flights(out=("FL-TP218", "FL-FI630"), back=("FL-TP217",)):
    return FlightProposal(outbound=ranked([f"{i}@{OUT}" for i in out]), inbound=ranked([f"{i}@{BACK}" for i in back]))


def stays(ids=("ST-LIS-ALF1", "ST-LIS-BAI1"), check_in="2027-05-11"):
    return StayProposal(options=ranked([f"{i}@{check_in}/{BACK}" for i in ids]))


def plan(items=None, plan_id="P1", rank=1):
    items = items or {"2027-05-12": [("AC-LIS-ALF1", "09:30"), ("AC-LIS-FADO1", "19:00")]}
    days = [DayPlan(date=d, items=[PlannedItem(activity_id=a, start=t) for a, t in v]) for d, v in items.items()]
    return ActivityPlan(plan_id=plan_id, days=days, rank=rank)


def activities(*plans):
    return ActivityProposal(plans=list(plans) or [plan()])


def nothing():
    return CritiqueOutput()


def objects(target, option_id, criterion="cost", message="Costs more than needed."):
    return CritiqueOutput(objections=[ObjectionDraft(
        target_agent=target, target_option_id=option_id, criterion=criterion, message=message)])


COUNTERS = {"flight": FlightCounter, "stay": StayCounter, "activity": ActivityCounter}


def respond(agent, proposal, decision="accept"):
    """Answer every open objection in the payload."""
    def item(payload):
        return COUNTERS[agent](proposal=proposal, responses=[
            ObjectionResponse(objection_id=o["id"], decision=decision, reason="ok")
            for o in payload["open_objections"]])
    return item


def script(flight=None, stay=None, activity=None, critiques=1, **extra):
    """A full script with empty critiques unless overridden."""
    out = {
        ("flight", "propose"): [flight or flights()],
        ("stay", "propose"): [stay or stays()],
        ("activity", "propose"): [activity or activities()],
    }
    for agent in ("flight", "stay", "activity"):
        out[(agent, "critique")] = [nothing()] * critiques
    for key, value in extra.items():
        out[tuple(key.split("_"))] = value
    return out
