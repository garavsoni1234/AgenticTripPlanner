"""IDs and cents in agent text become names and dollars."""

from trip_planner.plain import plain


def test_flights_stays_activities_and_money(data):
    flight = data.flights.schedules[0]
    stay = next(iter(data.stays.values()))
    activity = next(iter(data.activities.values()))
    text = (f"{flight.id}@2027-05-14 lands earlier; {stay.id} costs 17000 cents, "
            f"total rises from 206400 to 207400 cents ({activity.id}) on 2027-05-19 at $5.")
    out = plain(text, data)
    assert f"{flight.carrier} {'/'.join(flight.flight_numbers)} lands earlier" in out
    assert f"{stay.name} costs $170" in out and f"({activity.name})" in out
    assert "from $2,064 to $2,074" in out
    assert "2027-05-19 at $5" in out


def test_unknown_ids_and_plain_text_stay(data):
    assert plain("FL-NOPE and ST-NOPE are unknown, 12:40 and 3 stops", data) == \
        "FL-NOPE and ST-NOPE are unknown, 12:40 and 3 stops"


def test_questions_list_the_available_cities():
    from trip_planner.agents.intake import questions_for
    from trip_planner.models import IntakeQuestion

    asked = [IntakeQuestion(field="origin", question="No match for Atlanta. Another city?")]
    few = questions_for(["origin", "destination"], asked, ["Rome", "Boston"])
    assert few[0].choices == ["Boston", "Rome"] and "Available cities: Boston, Rome." in few[0].question
    assert few[1].choices == ["Boston", "Rome"]
    many = questions_for(["origin"], asked, [f"City{i:02d}" for i in range(30)])
    assert many[0].choices == [] and "knows 30 cities" in many[0].question
    assert questions_for(["origin"], asked)[0].question == asked[0].question


def test_world_cities_and_longer_place_names():
    import json

    from conftest import ROOT
    from trip_planner.tools.mock import lookup_place

    from trip_planner.data import MockData, Place

    world = [Place.model_validate(p) for p in json.loads((ROOT / "data" / "world_places.json").read_text())]
    assert len(world) >= 100 and {"Atlanta", "Delhi"} <= {p.city for p in world}
    data = MockData.__new__(MockData)
    object.__setattr__(data, "places", {p.code: p for p in world})
    assert lookup_place(data, "New Delhi")[0]["code"] == "DEL"
    assert lookup_place(data, "Atlanta, GA")[0]["code"] == "ATL"
