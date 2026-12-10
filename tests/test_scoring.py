import pytest
from conftest import load_brief
from helpers import plan

from trip_planner import scoring
from trip_planner.models import DEFAULT_PRIORITIES, Constraint
from test_constraints import evaluate


def test_weights_sum_to_one():
    assert sum(scoring.weights(DEFAULT_PRIORITIES).values()) == pytest.approx(1)


def test_single_candidate_normalises_to_one(data, brief):
    scored = scoring.score_pool([evaluate(data)], brief, data)[0].score
    assert scored.subscores["cost"] == scored.subscores["travel_time"] == scored.subscores["stay_location"] == 1


def test_ties_break_on_cost_then_id(data, brief):
    one = scoring.score_pool([evaluate(data)], brief, data)[0]
    cheap = one.model_copy(update={"id": "z", "cost": one.cost.model_copy(update={"total_cents": 1})})
    assert [c.id for c in sorted([one, cheap, one.model_copy(update={"id": "0"})], key=scoring.rank_key)][:2] == ["z", "0"]


def test_selection_is_distinct(data, brief):
    pool = [evaluate(data, out=o, stay=s) for o in ("FL-TP218", "FL-FI630") for s in ("ST-LIS-CHI1", "ST-LIS-ALF2")]
    chosen = scoring.select(scoring.score_pool(pool, brief, data), brief)
    assert len({scoring.trip_key(c) for _, c in chosen}) == len(chosen) == 3
    assert chosen[0][0] == "balanced"


def test_cheapest_is_skipped_when_not_cheaper(data, brief):
    pool = scoring.score_pool([evaluate(data)], brief, data)
    assert [label for label, _ in scoring.select(pool, brief)] == ["balanced"]


def test_runner_up_when_nothing_beats_the_balanced_option(data, brief):
    pool = [evaluate(data, out=o) for o in ("FL-TP218", "FL-FI630", "FL-DL264")]  # same stay for all
    labels = [label for label, _ in scoring.select(scoring.score_pool(pool, brief, data), brief)]
    assert labels[-1] == "runner-up" and not any(label.startswith("best") for label in labels)


@pytest.mark.parametrize("minutes,text", [(60, "1 extra hour"), (240, "4 extra hours"), (45, "45 extra minutes")])
def test_extra_time(minutes, text):
    assert scoring.extra_time(minutes) == text


def test_trade_off_text(data, brief):
    pool = scoring.score_pool([evaluate(data), evaluate(data, out="FL-FI630")], brief, data)
    nonstop = next(c for c in pool if c.outbound.stops == 0)
    stop = next(c for c in pool if c.outbound.stops == 1)
    saved = scoring.money(nonstop.cost.total_cents - stop.cost.total_cents)
    texts = [c.text for c in scoring.selection_compromises("B", "cheapest", stop, nonstop, brief)]
    assert texts == [f"Trade-off in B: 5 extra hours of travel to save {saved}.",
                     f"Trade-off in B: 1 more stop to save {saved}."]


def test_missed_preference_is_reported(data):
    brief = load_brief(soft=[Constraint(kind="max_stops", leg="both", number=0, label="Nonstop")], notes=["aisle seat"])
    extra, not_checked = scoring.preference_compromises(evaluate(data, brief, out="FL-FI630"), brief, data)
    assert extra[0].text == "Did not meet preference: Nonstop." and not_checked == ["aisle seat"]
