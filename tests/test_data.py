import json
import shutil

import pytest
from conftest import ROOT

from trip_planner.data import DataError, load_data
from trip_planner.tools import mock

import datetime as dt

DAY = dt.date(2027, 5, 10)


def test_places_and_flights(data):
    assert data.places["NYC"].airports == ["JFK", "EWR"] and data.places["ROM"].airports == ["FCO"]
    out = [s for s in data.flights.schedules if s.origin == "BOS" and s.destination == "LIS"]
    back = [s for s in data.flights.schedules if s.origin == "LIS" and s.destination == "BOS"]
    assert len(out) >= 6 and len(back) >= 6
    nonstop = next(s for s in out if s.stops == 0 and s.depart_time >= "17:00")
    assert any(s.stops == 1 and nonstop.base_fare_cents - s.base_fare_cents >= 15000
               and s.duration_min - nonstop.duration_min >= 180 for s in out)
    assert any(s.depart_time < "07:00" for s in out + back)
    assert any(s.arrive_time >= "23:00" for s in back)


def test_stays(data):
    lis = [s for s in data.stays.values() if s.city == "LIS"]
    assert len(lis) >= 10 and len({s.neighbourhood for s in lis}) >= 5
    assert sum("step_free" in s.features for s in lis) >= 2
    assert any("24h_reception" in s.features for s in lis)
    assert any(s.type == "guesthouse" and s.neighbourhood == "Graça" and s.check_in_until == "22:00"
               and "24h_reception" not in s.features for s in lis)
    assert any(s.type == "apartment" and "kitchen" in s.features for s in lis)
    assert min(s.nightly_base_cents for s in lis) <= 7000 and max(s.nightly_base_cents for s in lis) >= 40000


def test_activities(data):
    lis = [a for a in data.activities.values() if a.city == "LIS"]
    assert len(lis) >= 25 and sum(a.step_free for a in lis) >= 8
    assert {"food", "history", "old_town", "museum", "viewpoints", "music"} <= {t for a in lis for t in a.tags}
    assert any("1" not in a.opening_hours for a in lis)


def test_second_route(data):
    assert len(mock.search_flights(data, "NYC", "ROM", DAY)) >= 3
    assert len(mock.search_flights(data, "ROM", "NYC", DAY)) >= 3
    assert sum(s.city == "ROM" for s in data.stays.values()) >= 5
    assert sum(a.city == "ROM" for a in data.activities.values()) >= 10


@pytest.mark.parametrize("file,edit,needle", [
    ("stays.json", lambda d: d[0].update(neighbourhood="Nowhere"), "neighbourhood"),
    ("flights.json", lambda d: d["schedules"][0].update(origin="XXX"), "origin"),
    ("activities.json", lambda d: d[0]["opening_hours"].update({"1": [["9am", "17:00"]]}), "opening_hours"),
])
def test_broken_data_names_file_and_path(tmp_path, file, edit, needle):
    shutil.copytree(ROOT / "data" / "mock", tmp_path / "mock")
    path = tmp_path / "mock" / file
    content = json.loads(path.read_text(encoding="utf-8"))
    edit(content)
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(DataError) as error:
        load_data(tmp_path / "mock")
    assert file in str(error.value) and needle in str(error.value)
