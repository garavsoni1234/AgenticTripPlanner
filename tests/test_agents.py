import pytest
from conftest import load_brief
from helpers import OUT, activities, flights, objects, plan, ranked, respond, stays

from trip_planner.agents import activity, base, flight, stay
from trip_planner.config import Config
from trip_planner.llm import AgentOutputError, FakeLLM, FakeToolCalls, RunBudget
from trip_planner.models import CritiqueOutput, FlightCounter, FlightProposal, Objection
from trip_planner.tools import mock


def context(data, script):
    return base.AgentContext(FakeLLM(script), Config(), data, RunBudget(40, 3))


def repaired(result):
    return result.attempts == 2


def test_proposal_with_tool_calls(data, brief):
    search = FakeToolCalls([("search_flights", {"origin": "BOS", "destination": "LIS", "date": OUT,
                                                "max_stops": None, "earliest_departure": None,
                                                "latest_arrival": None})], flights())
    ctx = context(data, {("flight", "propose"): [search]})
    result = flight.propose(ctx, brief)
    assert result.attempts == 1 and not ctx.llm.tool_results[0][2]
    assert mock.get_flight(data, result.output.outbound[0].option_id).fare_cents_per_person == 42000


@pytest.mark.parametrize("bad", [
    FlightProposal(outbound=ranked([f"FL-TP218@{OUT}"]), inbound=ranked(["FL-TP217@2027-05-16"])),
    flights(out=("FL-NOPE",)),
])
def test_bad_flight_proposal_is_repaired(data, brief, bad):
    ctx = context(data, {("flight", "propose"): [bad, flights()]})
    assert repaired(flight.propose(ctx, brief))


def objection(target="flight", option=f"FL-TP218@{OUT}"):
    return Objection(id="o1-1", round=1, source="stay", severity="soft", target_agent=target,
                     target_option_id=option, message="m")


def test_counter_must_answer_every_objection(data, brief):
    missing = FlightCounter(proposal=flights(), responses=[])
    ctx = context(data, {("flight", "counter"): [missing, respond("flight", flights(), "reject")]})
    assert repaired(flight.counter(ctx, brief, flights(), [objection()], []))


def test_accept_without_change_fails(data, brief):
    ctx = context(data, {("flight", "counter"): [respond("flight", flights())] * 2})
    with pytest.raises(AgentOutputError):
        flight.counter(ctx, brief, flights(), [objection()], [])


@pytest.mark.parametrize("bad", [objects("stay", "ST-LIS-ALF1@x"), objects("flight", "FL-NOPE")])
def test_critique_targets_are_checked(data, brief, bad):
    ctx = context(data, {("stay", "critique"): [bad, CritiqueOutput()]})
    proposed = {"flight": {f"FL-TP218@{OUT}"}, "stay": {"ST-LIS-ALF1@x"}, "activity": {"P1"}}
    assert repaired(base.critique(ctx, "stay", brief, [], proposed, []))


def test_stay_dates_and_city(data, brief):
    arrivals = [brief.depart_date.replace(day=11)]
    wrong = stays(check_in="2027-05-10")
    rome = stays(("ST-ROM-CEN1",))
    for bad in (wrong, rome):
        ctx = context(data, {("stay", "propose"): [bad, stays()]})
        assert repaired(stay.propose(ctx, brief, arrivals))


@pytest.mark.parametrize("bad", [
    activities(plan({"2027-05-12": [("AC-LIS-ALF1", "09:30")], "2027-05-13": [("AC-LIS-ALF1", "09:30")]})),
    activities(plan({"2027-06-01": [("AC-LIS-ALF1", "09:30")]})),
])
def test_bad_plan_is_repaired(data, brief, bad):
    ctx = context(data, {("activity", "propose"): [bad, activities()]})
    out = mock.get_flight(data, f"FL-TP218@{OUT}")
    assert repaired(activity.propose(ctx, brief, out, None, None))


def test_payload_is_stable_and_ids_assigned(data):
    assert base.build_payload(brief=load_brief()) == base.build_payload(brief=load_brief())
    made = base.to_objection(objects("flight", "x").objections[0], "stay", 3, 2)
    assert (made.id, made.severity) == ("o3-2", "soft")
