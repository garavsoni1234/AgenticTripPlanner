"""Tool definitions the agents are given."""

from __future__ import annotations

import datetime as dt

from ..data import MockData
from ..llm import ToolSpec
from ..models import HHMM, InterestTag, Model, StayFeature, StayType
from . import mock


class LookupPlaceInput(Model):
    query: str


class SearchFlightsInput(Model):
    origin: str
    destination: str
    date: dt.date
    max_stops: int | None
    earliest_departure: HHMM | None
    latest_arrival: HHMM | None


class OptionIdInput(Model):
    option_id: str


class SearchStaysInput(Model):
    city: str
    check_in: dt.date
    check_out: dt.date
    guests: int
    max_nightly_cents: int | None
    required_features: list[StayFeature]
    neighbourhood: str | None
    type: StayType | None


class SearchActivitiesInput(Model):
    city: str
    date: dt.date | None
    tags: list[InterestTag]
    neighbourhood: str | None
    step_free_only: bool


class ActivityIdInput(Model):
    activity_id: str


class TravelTimeInput(Model):
    city: str
    from_neighbourhood: str
    to_neighbourhood: str


def _dump(value):
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _spec(name: str, description: str, model, fn, prefetch=None) -> ToolSpec:
    wrapped = (lambda payload: _dump(prefetch(payload))) if prefetch else None
    return ToolSpec(name, description, model, lambda args: _dump(fn(args)), wrapped)


def _flights_up_front(data: MockData):
    def run(payload: dict):
        brief = payload.get("brief")
        if not brief:
            return None
        legs = (("outbound", "origin", "destination", "depart_date"),
                ("return", "destination", "origin", "return_date"))
        return {
            leg: _dump(mock.search_flights(data, brief[a], brief[b], dt.date.fromisoformat(brief[d])))
            for leg, a, b, d in legs
        }

    return run


def _stays_up_front(data: MockData):
    def run(payload: dict):
        brief, dates = payload.get("brief"), payload.get("stay_dates")
        if not brief or not dates:
            return None
        guests = brief["travellers"]["adults"] + brief["travellers"]["children"]
        return mock.search_stays(
            data, brief["destination"], dt.date.fromisoformat(dates["check_in"]),
            dt.date.fromisoformat(dates["check_out"]), guests)

    return run


def _activities_up_front(data: MockData):
    def run(payload: dict):
        brief = payload.get("brief")
        return mock.search_activities(data, brief["destination"]) if brief else None

    return run


def _places_up_front(data: MockData):
    return lambda payload: [
        {"code": p.code, "city": p.city, "country": p.country, "airports": p.airports} for p in data.places.values()
    ]


def _travel_times_up_front(data: MockData):
    def run(payload: dict):
        brief = payload.get("brief")
        return data.travel_times.get(brief["destination"], {}) if brief else None

    return run


def intake_tools(data: MockData) -> list[ToolSpec]:
    return [
        _spec("lookup_place", "Find a city code by city name or airport code.", LookupPlaceInput,
              lambda a: mock.lookup_place(data, a.query), _places_up_front(data)),
    ]


def flight_tools(data: MockData) -> list[ToolSpec]:
    return [
        _spec("search_flights", "Search one-way flights for a date. Fares are per person, in cents.",
              SearchFlightsInput, lambda a: mock.search_flights(data, **a.model_dump()), _flights_up_front(data)),
        _spec("get_flight", "Get one flight option by its ID.", OptionIdInput,
              lambda a: mock.get_flight(data, a.option_id)),
    ]


def stay_tools(data: MockData) -> list[ToolSpec]:
    return [
        _spec("search_stays", "Search places to stay. Prices are per room per night, in cents.",
              SearchStaysInput, lambda a: mock.search_stays(data, **dict(a)), _stays_up_front(data)),
        _spec("get_stay", "Get one stay option by its ID.", OptionIdInput,
              lambda a: mock.get_stay(data, a.option_id)),
    ]


def activity_tools(data: MockData) -> list[ToolSpec]:
    return [
        _spec("search_activities", "Search activities. Prices are per person, in cents.",
              SearchActivitiesInput, lambda a: mock.search_activities(data, **dict(a)), _activities_up_front(data)),
        _spec("get_activity", "Get one activity by its ID.", ActivityIdInput,
              lambda a: mock.get_activity(data, a.activity_id)),
        _spec("travel_time", "Minutes between two neighbourhoods.", TravelTimeInput,
              lambda a: mock.travel_time(data, **dict(a)), _travel_times_up_front(data)),
    ]
