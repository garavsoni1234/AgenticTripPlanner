from conftest import load_brief
from helpers import OUT, activities, flights, nothing, objects, plan, respond, script, stays

from trip_planner import constraints, coordinator, db
from trip_planner.config import Config
from trip_planner.llm import AgentRefusalError
from trip_planner.tools import mock

TP218 = f"FL-TP218@{OUT}"
BAI1 = "ST-LIS-BAI1@2027-05-11/2027-05-15"


def events(conn, result):
    return db.RunRepo(conn).events(result.run_id)


def test_settled_in_round_one(run, conn):
    result, llm, trip_id = run(script())
    assert (result.outcome, result.rounds) == ("settled", 1)
    assert [c for _, c, _ in llm.calls] == ["propose"] * 3 + ["critique"] * 3
    assert len(result.itineraries) >= 2
    assert all(i.candidate.feasible for i in result.itineraries)
    # persisted run, events and itineraries match the result
    saved = db.RunRepo(conn).get(result.run_id)
    assert (saved["outcome"], saved["rounds"], saved["llm_calls"]) == ("settled", 1, 6)
    assert db.ItineraryRepo(conn).list_for_run(result.run_id) == result.itineraries
    assert [e["seq"] for e in events(conn, result)] == list(range(1, len(events(conn, result)) + 1))
    assert db.TripRepo(conn).get(trip_id).status == "planned"


def test_check_in_conflict_is_settled_by_stay_counter(run):
    late = flights(out=("FL-AF333",))
    closed = stays(("ST-LIS-GRA1", "ST-LIS-CHI2"), check_in="2027-05-10")
    open_late = stays(("ST-LIS-BAI1", "ST-LIS-BAI2"), check_in="2027-05-10")
    result, llm, _ = run(script(
        flight=late, stay=closed, critiques=2, stay_counter=[respond("stay", open_late)]))
    assert (result.outcome, result.rounds) == ("settled", 2)
    objection = next(p for a, c, p in llm.calls if c == "counter")["open_objections"][0]
    assert objection["constraint_ref"] == "S1" and objection["severity"] == "hard"
    assert any(c.source == "negotiation" for i in result.itineraries for c in i.compromises)


def test_rejected_objection_is_not_raised_again(run, conn):
    s = script(critiques=2, flight_counter=[respond("flight", flights(), "reject"), ],
               stay_counter=[])
    s[("activity", "critique")] = [objects("flight", TP218)] * 2
    s[("stay", "critique")] = [objects("activity", "P1", "pace"), nothing()]
    s[("activity", "counter")] = [respond("activity", activities(plan({"2027-05-13": [("AC-LIS-BEL1", "10:00")]})))]
    result, _, _ = run(s)
    raised = [e["payload"] for e in events(conn, result) if e["kind"] == "objection"]
    assert [p["target_agent"] for p in raised].count("flight") == 1
    assert result.outcome == "settled" and result.rounds == 2


def test_stalemate_when_everything_is_rejected(run):
    s = script(flight_counter=[respond("flight", flights(), "reject")])
    s[("activity", "critique")] = [objects("flight", TP218)]
    result, _, _ = run(s)
    assert (result.outcome, result.rounds) == ("stalemate", 2)
    assert result.itineraries


def test_max_rounds(run):
    swapped = flights(out=("FL-FI630", "FL-TP218"))
    s = script(critiques=2, flight_counter=[respond("flight", swapped)],
               stay_counter=[respond("stay", stays(("ST-LIS-BAI1", "ST-LIS-ALF1")))])
    s[("activity", "critique")] = [objects("flight", TP218), objects("stay", BAI1, "stay_comfort")]
    result, llm, _ = run(s)
    assert (result.outcome, result.rounds) == ("max_rounds", 3)
    assert [c for _, c, _ in llm.calls].count("critique") == 6


def test_no_feasible_plan_offers_a_budget_that_works(run, data, conn):
    brief = load_brief("infeasible")
    s = script(critiques=2, flight_counter=[respond("flight", flights(), "reject")],
               stay_counter=[respond("stay", stays(), "reject")],
               activity_counter=[respond("activity", activities(), "reject")])
    result, llm, trip_id = run(s, brief)
    assert result.outcome == "no_feasible" and not result.itineraries
    assert "H-BUDGET" in result.collisions[0].constraint_ids
    raise_budget = result.collisions[0].relax_options[0]
    assert raise_budget.description.startswith("Raise budget to $")
    relaxed = coordinator.apply_patch(brief, raise_budget.patch)
    pool = [constraints.evaluate(relaxed, data, mock.get_flight(data, o), mock.get_flight(data, i), s, plan())
            for o in (TP218, f"FL-FI630@{OUT}") for i in ("FL-TP217@2027-05-15",)
            for s in ("ST-LIS-ALF1", "ST-LIS-BAI1")]
    assert any(c.feasible for c in pool)
    assert db.TripRepo(conn).get(trip_id).status == "no_feasible"


def test_cost_limit_presents_the_round_one_pool(run):
    config = Config.model_validate({"limits": {"max_llm_calls_per_run": 6}})
    s = script()
    s[("activity", "critique")] = [objects("flight", TP218)]
    result, _, _ = run(s, config=config)
    assert result.outcome == "cost_limit" and result.rounds == 2
    assert result.itineraries and "Stopped early" in result.message


def test_refusal_during_counter_keeps_previous_proposal(run, conn):
    s = script(stay_counter=[AgentRefusalError("general_harms")])
    s[("activity", "critique")] = [objects("stay", BAI1)]
    result, _, _ = run(s)
    assert result.outcome == "stalemate" and result.itineraries
    reasons = [e["payload"].get("reason") for e in events(conn, result) if e["kind"] == "response"]
    assert reasons == ["agent unavailable"]
