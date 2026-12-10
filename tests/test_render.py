"""Golden-text tests. Regenerate files in tests/golden only after reviewing the change."""

import datetime as dt
from pathlib import Path

import pytest
from conftest import ROOT, TODAY, load_brief
from helpers import activities, flights, respond, script, stays

from trip_planner import coordinator, db, render
from trip_planner.config import Config
from trip_planner.data import load_data
from trip_planner.llm import FakeLLM

GOLDEN = Path(__file__).parent / "golden"


def negotiate(steps, brief):
    data = load_data(ROOT / "data" / "mock")
    conn = db.connect(":memory:")
    trip_id = db.TripRepo(conn).create("Test", brief)
    ids = iter(range(100))
    deps = coordinator.Deps(Config(), data, conn, FakeLLM(steps), TODAY, lambda p: f"{p}{next(ids):08x}")
    return coordinator.negotiate(trip_id, brief, deps), data


def golden_outputs() -> dict[str, str]:
    brief = load_brief()
    result, data = negotiate(script(), brief)
    infeasible = script(
        critiques=2, flight_counter=[respond("flight", flights(), "reject")],
        stay_counter=[respond("stay", stays(), "reject")],
        activity_counter=[respond("activity", activities(), "reject")])
    nothing, _ = negotiate(infeasible, load_brief("infeasible"))
    changed = load_brief(budget_cents=700000, return_date=dt.date(2027, 5, 16))
    return {
        "options.txt": render.options_block(result.itineraries) + "\n",
        "export.md": render.markdown("Lisbon May 2027", "planned", brief, result.itineraries[0], data),
        "diff.txt": render.brief_diff(brief, changed, data) + "\n",
        "collision.txt": render.collision_block(nothing) + "\n",
    }


@pytest.mark.parametrize("name", ["options.txt", "export.md", "diff.txt", "collision.txt"])
def test_golden(name):
    assert golden_outputs()[name] == (GOLDEN / name).read_text(encoding="utf-8")
