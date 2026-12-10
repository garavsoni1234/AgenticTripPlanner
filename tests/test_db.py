import pytest
from conftest import load_brief

from trip_planner import db
from trip_planner.models import UsageTotals


def test_migrations_and_upgrade_keep_data(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path, target_version=1)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    trip_id = db.TripRepo(conn).create("T", load_brief())
    db.migrate(conn)
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert db.TripRepo(conn).get(trip_id).title == "T"


def test_trip_repo(conn):
    repo = db.TripRepo(conn)
    trip_id = repo.create("T", load_brief())
    repo.update_brief(trip_id, load_brief(budget_cents=1000))
    assert repo.get(trip_id).brief.budget_cents == 1000 and len(repo.list()) == 1
    assert repo.delete(trip_id) and repo.get(trip_id) is None


def test_preferences(conn):
    prefs = db.PrefsRepo(conn)
    with pytest.raises(db.PreferenceError):
        prefs.set("default_pace", "fast")
    prefs.set("default_travellers", '{"adults":2,"children":0}')
    assert prefs.get_all()["default_travellers"] == {"adults": 2, "children": 0}
    assert prefs.unset("default_travellers") and prefs.get_all() == {}


def test_event_sequence_and_cascade(conn):
    trips, runs = db.TripRepo(conn), db.RunRepo(conn)
    trip_id = trips.create("T", load_brief())
    for _ in range(2):
        run_id = runs.start(trip_id, load_brief(), "{}")
        for _ in range(3):
            runs.add_event(run_id, 1, "propose", "flight", "proposal", {})
        runs.finish(run_id, "settled", 1, UsageTotals())
        assert [e["seq"] for e in runs.events(run_id)] == [1, 2, 3]
    trips.delete(trip_id)
    for table in ("negotiation_runs", "negotiation_events", "itineraries"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
