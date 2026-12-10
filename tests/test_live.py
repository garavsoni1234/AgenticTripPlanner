"""One real end-to-end run. Costs money; skipped unless explicitly enabled."""

import io
import os

import pytest
from conftest import ROOT

from trip_planner import cli, constraints, db
from trip_planner.config import Config

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("TRIP_PLANNER_LIVE_TESTS") != "1", reason="live tests are off"),
]


def test_lisbon_example(tmp_path, data):
    request = ("5 days in Lisbon from Boston, 10 to 15 May 2027, two adults, $6,000 total. "
               "We love food and old neighbourhoods. No early flights.")
    path = tmp_path / "t.db"
    code = cli.main(["--db", str(path), "--data-dir", str(ROOT / "data" / "mock"), "plan", "--no-input", request],
                    stdin=io.StringIO(), stdout=io.StringIO())
    assert code == 0
    conn = db.connect(path)
    trip = db.TripRepo(conn).list()[0]
    run = db.RunRepo(conn).list_for_trip(trip.id)[0]
    assert run["outcome"] in ("settled", "max_rounds", "stalemate")
    assert run["est_cost_usd"] < Config().limits.max_cost_usd_per_run
    itineraries = db.ItineraryRepo(conn).list_for_run(run["id"])
    assert len(itineraries) >= 2
    for it in itineraries:
        c = it.candidate
        violations, _ = constraints.check_candidate(trip.brief, data, c.outbound, c.inbound, c.stay, c.plan, c.cost)
        assert violations == []
