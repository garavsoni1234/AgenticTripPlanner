"""Live data, using canned SerpApi responses shaped like the documented ones. No network."""

import io

import pytest
from conftest import ROOT, TODAY, load_brief
from helpers import activities, nothing, plan, ranked

from trip_planner import cli, db, live
from trip_planner.llm import FakeLLM
from trip_planner.models import FlightProposal, IntakeOutput, StayProposal, TripBriefDraft


def flight(number, depart, arrive, price, origin, destination):
    return {"flights": [{"departure_airport": {"id": origin, "time": depart},
                         "arrival_airport": {"id": destination, "time": arrive},
                         "airline": "TAP", "flight_number": number}],
            "total_duration": 400, "price": price}


def hotel(name, price, lat=48.857, lon=2.352):
    return {"type": "hotel", "name": name, "property_token": name, "overall_rating": 4.5,
            "gps_coordinates": {"latitude": lat, "longitude": lon}, "check_in_time": "3:00\u202fPM",
            "rate_per_night": {"extracted_lowest": price}, "amenities": ["Free Wi-Fi", "Breakfast ($)"]}


def fake_fetch(params, key):
    assert key == "secret"
    if params["engine"] == "google_hotels":
        return {"properties": [hotel("Hotel One", 150), hotel("Hotel Two", 90, 48.9), {"name": "No price"}]}
    if params["departure_id"].startswith("JFK"):
        return {"best_flights": [flight("TP 1", "2027-05-10 18:00", "2027-05-11 07:00", 400, "JFK", "CDG")],
                "other_flights": [flight("TP 3", "2027-05-10 20:00", "2027-05-11 09:00", 350, "EWR", "ORY"),
                                  {"flights": [], "price": 1}]}
    return {"best_flights": [flight("TP 2", "2027-05-15 12:00", "2027-05-15 15:00", 380, "CDG", "JFK")]}


def paris(data):
    return live.with_world_places(data, ROOT / "data" / "world_places.json")


def test_results_are_converted(data, conn):
    brief = load_brief(origin="NYC", destination="PAR")
    client = live.SerpApi("secret", conn, fake_fetch)
    result = live.load_live(paris(data), brief, client)
    assert [s.id for s in result.flights.schedules] == ["LV-TP1", "LV-TP3", "LV-TP2"]
    first = result.flights.schedules[0]
    assert (first.arrive_day_offset, first.base_fare_cents, first.stops) == (1, 40000, 0)
    one = next(s for s in result.stays.values() if s.name == "Hotel One")
    assert len(result.stays) == 2 and one.check_in_from == "15:00" and one.check_in_until is None
    assert one.features == ["wifi"] and "step_free" in one.unknown_features
    assert "SerpApi" in result.source_note and data.flights.schedules[0].id.startswith("FL-")


def test_searches_are_cached(data, conn):
    client = live.SerpApi("secret", conn, fake_fetch)
    brief = load_brief(origin="NYC", destination="PAR")
    live.load_live(paris(data), brief, client)
    live.load_live(paris(data), brief, client)
    assert client.searches == 3


def test_provider_error_and_empty_results(conn):
    empty = {"error": "Google Flights hasn't returned any results for this query."}
    assert live.SerpApi("k", conn, lambda p, k: empty).search({"engine": "google_flights"}) == empty
    with pytest.raises(live.LiveDataError, match="run out"):
        live.SerpApi("k", conn, lambda p, k: {"error": "run out of searches"}).search({"engine": "google_hotels"})


def test_cli_plans_a_city_outside_the_sample_data(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SERPAPI_API_KEY", "secret")
    real = live.SerpApi
    monkeypatch.setattr(live, "SerpApi", lambda key, conn: real(key, conn, fake_fetch))
    draft = TripBriefDraft.model_validate(dict(
        origin="NYC", destination="PAR", depart_date="2027-05-10", return_date="2027-05-15",
        travellers={"adults": 2}, budget_cents=500000))

    def stays(_):
        ids = [f"{live.parse_hotels({'properties': [hotel(n, 1)]}, paris_place, TODAY, TODAY)[0].id}"
               "@2027-05-11/2027-05-15" for n in ("Hotel One", "Hotel Two")]
        return StayProposal(options=ranked(ids))

    from trip_planner.data import load_data
    paris_place = paris(load_data(ROOT / "data" / "mock")).places["PAR"]
    steps = {
        ("intake", "parse"): [IntakeOutput(brief=draft)],
        ("flight", "propose"): [FlightProposal(outbound=ranked(["LV-TP1@2027-05-10", "LV-TP3@2027-05-10"]),
                                               inbound=ranked(["LV-TP2@2027-05-15"]))],
        ("stay", "propose"): [stays],
        ("activity", "propose"): [activities(plan({"2027-05-12": []}))],
        **{(a, "critique"): [nothing()] for a in ("flight", "stay", "activity")},
    }
    out = io.StringIO()
    code = cli.main(["--db", str(tmp_path / "t.db"), "--data-dir", str(ROOT / "data" / "mock"),
                     "plan", "--no-input", "Paris"], llm=FakeLLM(steps), today=TODAY, stdin=io.StringIO(), stdout=out)
    text = out.getvalue()
    assert code == 0 and "Searching live flights" in text and "via SerpApi" in text
    assert "Not checked: check-in closing time at Hotel" in text and "secret" not in text
    conn = db.connect(tmp_path / "t.db")
    trip = db.TripRepo(conn).list()[0]
    exported = io.StringIO()
    cli.main(["--db", str(tmp_path / "t.db"), "--data-dir", str(ROOT / "data" / "mock"), "export", trip.id],
             stdout=exported)
    assert "via SerpApi" in exported.getvalue() and "mock data" not in exported.getvalue()
