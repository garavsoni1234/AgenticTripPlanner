import pytest
from conftest import load_brief
from helpers import BACK, OUT, plan

from trip_planner import constraints
from trip_planner.models import Constraint
from trip_planner.tools import mock

NIGHTS = "ST-LIS-ALF1"


def evaluate(data, brief=None, out="FL-TP218", back="FL-TP217", stay=NIGHTS, activities=None):
    return constraints.evaluate(
        brief or load_brief(), data, mock.get_flight(data, f"{out}@{OUT}"), mock.get_flight(data, f"{back}@{BACK}"),
        stay, activities or plan())


def violated(candidate):
    return {v.constraint_id for v in candidate.violations}


# kind, params, passing overrides, failing overrides
RULES = [
    ("earliest_departure", dict(leg="outbound", time="18:00"), {}, {"out": "FL-AF333"}),
    ("latest_arrival", dict(leg="return", time="18:00"), {}, {"back": "FL-TP219"}),
    ("max_stops", dict(leg="both", number=0), {}, {"out": "FL-FI630"}),
    ("stay_feature", dict(tag="breakfast"), {}, {"stay": "ST-LIS-ALF2"}),
    ("stay_type", dict(tag="boutique_hotel"), {}, {"stay": "ST-LIS-ALF2"}),
    ("max_minutes_to_center", dict(number=12), {}, {"stay": "ST-LIS-GRA1"}),
    ("min_stay_rating", dict(number=4.5), {}, {"stay": "ST-LIS-ALF2"}),
    ("accessibility", dict(tag="step_free"),
     {"stay": "ST-LIS-BAI1", "activities": plan({"2027-05-12": [("AC-LIS-BAI1", "12:00")]})}, {}),
    ("must_include_activity", dict(tag="music"), {}, {"activities": plan({"2027-05-12": [("AC-LIS-SE1", "10:00")]})}),
]


@pytest.mark.parametrize("kind,params,good,bad", RULES, ids=[r[0] for r in RULES])
def test_rule(data, kind, params, good, bad):
    brief = load_brief(hard=[Constraint(kind=kind, label=kind, **params)])
    assert "H1" not in violated(evaluate(data, brief, **good))
    assert "H1" in violated(evaluate(data, brief, **bad))


def test_system_rules(data):
    assert violated(evaluate(data)) == set()
    assert "H-BUDGET" in violated(evaluate(data, load_brief(budget_cents=1000)))
    assert "H-DATES" in violated(evaluate(data, load_brief(depart_date="2027-05-09")))
    assert "S1" in violated(evaluate(data, out="FL-AF333", stay="ST-LIS-GRA1"))
    assert "S1" not in violated(evaluate(data, out="FL-AF333", stay="ST-LIS-BAI1"))
    assert "S5" in violated(evaluate(data, load_brief(origin="NYC")))
    same_day = load_brief(return_date="2027-05-11")
    candidate = constraints.evaluate(
        same_day, data, mock.get_flight(data, "FL-TP218@2027-05-10"),
        mock.get_flight(data, "FL-S4128@2027-05-11"), NIGHTS, plan())
    assert {"S3", "S4"} <= violated(candidate)


def test_cost(data):
    cost = evaluate(data, load_brief(travellers={"adults": 3})).cost
    # nights 11-14 May: Tue, Wed, Thu, Fri (weekend), 2 rooms
    assert cost.stay_cents == (13000 * 3 + 15600) * 2
    assert cost.flights_cents == (42000 + 46000) * 3
    assert cost.activities_cents == (2000 + 6500) * 3
    assert cost.daily_spend_cents == 6000 * 3 * 4
    assert cost.total_cents == cost.flights_cents + cost.stay_cents + cost.activities_cents + cost.daily_spend_cents


def test_trimming(data):
    activities = plan({
        "2027-05-11": [("AC-LIS-BAI1", "09:00"), ("AC-LIS-BAI2", "15:00")],   # arrive 08:50; 09:00 too soon
        "2027-05-12": [("AC-LIS-ALF1", "09:30"), ("AC-LIS-CAST1", "10:00"), ("AC-LIS-FADO1", "10:00")],
        "2027-05-15": [("AC-LIS-SE1", "10:00"), ("AC-LIS-BEL3", "08:00")],     # leaves 12:30
        "2027-05-20": [("AC-LIS-BAI3", "10:00")],
    })
    candidate = evaluate(data, activities=activities)
    kept = [i.activity_id for _, i in constraints.kept_items(candidate.plan)]
    assert kept == ["AC-LIS-BAI2", "AC-LIS-ALF1", "AC-LIS-BEL3"]
    assert len(candidate.dropped) == 5
    needs_music = load_brief(hard=[Constraint(kind="must_include_activity", tag="music", label="Music")])
    assert "H1" in violated(evaluate(data, needs_music, activities=plan({"2027-05-12": [("AC-LIS-FADO1", "10:00")]})))


def test_unknown_facts(data):
    good = evaluate(data, stay="ST-LIS-BAI1")
    stay = good.stay.model_copy(update={"features": [], "unknown_features": ["step_free", "24h_reception"],
                                        "check_in_until": None})
    brief = load_brief(hard=[Constraint(kind="accessibility", tag="step_free", label="Step-free")])
    cost = constraints.cost_breakdown(brief, data, good.outbound, good.inbound, stay, good.plan)
    violations, unverified = constraints.check_candidate(brief, data, good.outbound, good.inbound, stay,
                                                         good.plan, cost)
    assert any("not confirmed" in v.message for v in violations if v.target_agent == "stay")
    assert [u.constraint_id for u in unverified] == ["S1"]
    activity = data.activities["AC-LIS-ALF1"]
    data.activities["AC-LIS-ALF1"] = activity.model_copy(update={"opening_hours": None})
    try:
        trimmed, dropped, notes = constraints.trim_plan(plan(), good.outbound, good.inbound, data)
    finally:
        data.activities["AC-LIS-ALF1"] = activity
    assert not dropped and notes[0].field == "opening_hours"
