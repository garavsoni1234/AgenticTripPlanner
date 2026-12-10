import datetime as dt

import pytest

from trip_planner.llm import ToolInputError
from trip_planner.tools import mock

MON, SAT, TUE = dt.date(2027, 5, 10), dt.date(2027, 5, 15), dt.date(2027, 5, 11)


def test_weekend_pricing_and_rounding(data):
    base = mock.get_flight(data, f"FL-TP217@{MON}").fare_cents_per_person
    assert (base, mock.get_flight(data, f"FL-TP217@{SAT}").fare_cents_per_person) == (40000, 46000)
    stay = mock.search_stays(data, "LIS", dt.date(2027, 5, 13), dt.date(2027, 5, 15), 2, neighbourhood="Alfama",
                             type="boutique_hotel")[0]
    assert stay.nightly_cents == [13000, 15600]


def test_weekday_filter(data):
    assert not [f for f in mock.search_flights(data, "BOS", "LIS", TUE) if f.schedule_id == "FL-BA212"]


def test_rooms_filters_order_and_cap(data):
    options = mock.search_stays(data, "LIS", MON, TUE, 3)
    assert next(o for o in options if o.stay_id == "ST-LIS-ALF1").rooms == 2
    assert options == mock.search_stays(data, "LIS", MON, TUE, 3)
    only = mock.search_stays(data, "LIS", MON, TUE, 2, required_features=["step_free"], max_nightly_cents=20000)
    assert only and all("step_free" in o.features for o in only)
    assert all(f.stops == 0 for f in mock.search_flights(data, "BOS", "LIS", MON, max_stops=0))
    assert len(mock.search_activities(data, "LIS")) == 20


def test_unknown_ids(data):
    for fn, arg in ((mock.get_flight, "x@y"), (mock.get_stay, "x@2027-05-10/2027-05-11"), (mock.get_activity, "x")):
        with pytest.raises(ToolInputError):
            fn(data, arg)
