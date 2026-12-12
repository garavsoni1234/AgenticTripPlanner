"""Load and validate the mock travel data (SPEC section 9)."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field, TypeAdapter, ValidationError

from .models import HHMM, Activity, Cents, InterestTag, Model, StayFeature, StayType


class DataError(Exception):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("invalid mock data\n  " + "\n  ".join(problems))


class Place(Model):
    code: str
    city: str
    country: str
    airports: list[str]
    daily_spend_cents_per_person: Cents
    neighbourhoods: list[str]
    latitude: float | None = None
    longitude: float | None = None


class FlightSchedule(Model):
    id: str
    carrier: str
    flight_numbers: list[str]
    origin: str
    destination: str
    depart_time: HHMM
    arrive_time: HHMM
    arrive_day_offset: int
    duration_min: int
    stops: int
    stop_airports: list[str]
    days_of_week: list[int]
    valid_from: dt.date
    valid_to: dt.date
    base_fare_cents: Cents


class FlightFile(Model):
    weekend_days: list[int]
    weekend_multiplier: float
    schedules: list[FlightSchedule]


class Stay(Model):
    id: str
    name: str
    city: str
    neighbourhood: str
    type: StayType
    rating: float = Field(ge=0, le=5)
    minutes_to_center: int
    features: list[StayFeature]
    check_in_from: HHMM
    check_in_until: HHMM | None
    unknown_features: list[StayFeature] = Field(default_factory=list)
    check_out_by: HHMM
    max_guests_per_room: int = Field(ge=1)
    nightly_base_cents: Cents
    weekend_multiplier: float
    available_from: dt.date
    available_to: dt.date
    blackout_dates: list[dt.date]


@dataclass
class MockData:
    places: dict[str, Place]
    flights: FlightFile
    stays: dict[str, Stay]
    activities: dict[str, Activity]
    travel_times: dict[str, dict[str, int]]
    source_note: str = ""  # set when flights and stays are live

    def minutes_between(self, city: str, a: str, b: str) -> int:
        if a == b:
            return 0
        return self.travel_times.get(city, {}).get("|".join(sorted((a, b))), 30)

    def airports_of(self, code: str) -> list[str]:
        """Airports for a city code, or the airport itself."""
        if code in self.places:
            return self.places[code].airports
        return [code]


_FILES = {
    "places.json": TypeAdapter(list[Place]),
    "flights.json": TypeAdapter(FlightFile),
    "stays.json": TypeAdapter(list[Stay]),
    "activities.json": TypeAdapter(list[Activity]),
    "travel_times.json": TypeAdapter(dict[str, dict[str, int]]),
}


def load_data(directory: str | Path) -> MockData:
    directory = Path(directory)
    problems: list[str] = []
    loaded: dict = {}
    for name, adapter in _FILES.items():
        path = directory / name
        try:
            loaded[name] = adapter.validate_python(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            problems.append(f"{path}: file not found")
        except json.JSONDecodeError as e:
            problems.append(f"{path}: invalid JSON at line {e.lineno}: {e.msg}")
        except ValidationError as e:
            for err in e.errors():
                where = ".".join(map(str, err["loc"]))
                problems.append(f"{path}: {where}: {err['msg']}")
    if problems:
        raise DataError(problems)

    places = {p.code: p for p in loaded["places.json"]}
    flights: FlightFile = loaded["flights.json"]
    airports = {a for p in places.values() for a in p.airports}

    def bad(file: str, where: str, message: str):
        problems.append(f"{directory / file}: {where}: {message}")

    for file, items in (("stays.json", loaded["stays.json"]), ("activities.json", loaded["activities.json"])):
        seen: set[str] = set()
        for i, item in enumerate(items):
            if item.id in seen:
                bad(file, f"{i}.id", f"duplicate id {item.id}")
            seen.add(item.id)
            if item.city not in places:
                bad(file, f"{i}.city", f"unknown city {item.city}")
            elif item.neighbourhood not in places[item.city].neighbourhoods:
                bad(file, f"{i}.neighbourhood", f"unknown neighbourhood {item.neighbourhood}")

    for i, stay in enumerate(loaded["stays.json"]):
        if stay.check_in_until is None:
            bad("stays.json", f"{i}.check_in_until", "required")

    for i, activity in enumerate(loaded["activities.json"]):
        if activity.opening_hours is None or activity.step_free is None:
            bad("activities.json", str(i), "opening_hours and step_free are required")

    seen = set()
    for i, s in enumerate(flights.schedules):
        if s.id in seen:
            bad("flights.json", f"schedules.{i}.id", f"duplicate id {s.id}")
        seen.add(s.id)
        for fld in ("origin", "destination"):
            if getattr(s, fld) not in airports:
                bad("flights.json", f"schedules.{i}.{fld}", f"unknown airport {getattr(s, fld)}")

    for city, pairs in loaded["travel_times.json"].items():
        if city not in places:
            bad("travel_times.json", city, "unknown city")
            continue
        for key in pairs:
            names = key.split("|")
            if len(names) != 2 or names != sorted(names) or any(n not in places[city].neighbourhoods for n in names):
                bad("travel_times.json", f"{city}.{key}", "needs two known neighbourhoods in sorted order")

    if problems:
        raise DataError(problems)
    return MockData(
        places=places,
        flights=flights,
        stays={s.id: s for s in loaded["stays.json"]},
        activities={a.id: a for a in loaded["activities.json"]},
        travel_times=loaded["travel_times.json"],
    )


__all__ = ["DataError", "FlightSchedule", "InterestTag", "MockData", "Place", "Stay", "load_data"]
