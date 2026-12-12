"""Search functions over the mock data (SPEC section 9)."""

from __future__ import annotations

import datetime as dt

from ..data import FlightSchedule, MockData, Stay
from ..llm import ToolInputError
from ..models import Activity, FlightOption, InterestTag, StayFeature, StayOption, StayType

LIMIT = 20


def _round_dollar(cents: float) -> int:
    return int(cents / 100 + 0.5) * 100


def _operates(s: FlightSchedule, date: dt.date) -> bool:
    return s.valid_from <= date <= s.valid_to and date.isoweekday() in s.days_of_week


def flight_option(data: MockData, s: FlightSchedule, date: dt.date) -> FlightOption:
    weekend = date.isoweekday() in data.flights.weekend_days
    fare = _round_dollar(s.base_fare_cents * (data.flights.weekend_multiplier if weekend else 1))
    return FlightOption(
        id=f"{s.id}@{date.isoformat()}",
        schedule_id=s.id,
        carrier=s.carrier,
        flight_numbers=s.flight_numbers,
        origin=s.origin,
        destination=s.destination,
        depart_date=date,
        depart_time=s.depart_time,
        arrive_date=date + dt.timedelta(days=s.arrive_day_offset),
        arrive_time=s.arrive_time,
        duration_min=s.duration_min,
        stops=s.stops,
        stop_airports=s.stop_airports,
        fare_cents_per_person=fare,
    )


def search_flights(
    data: MockData, origin: str, destination: str, date: dt.date,
    max_stops: int | None = None, earliest_departure: str | None = None, latest_arrival: str | None = None,
) -> list[FlightOption]:
    origins, destinations = data.airports_of(origin), data.airports_of(destination)
    found = []
    for s in data.flights.schedules:
        if s.origin not in origins or s.destination not in destinations or not _operates(s, date):
            continue
        if max_stops is not None and s.stops > max_stops:
            continue
        if earliest_departure and s.depart_time < earliest_departure:
            continue
        if latest_arrival and s.arrive_time > latest_arrival:
            continue
        found.append(flight_option(data, s, date))
    found.sort(key=lambda f: (f.fare_cents_per_person, f.depart_time, f.id))
    return found[:LIMIT]


def get_flight(data: MockData, option_id: str) -> FlightOption:
    schedule_id, _, day = option_id.partition("@")
    try:
        date = dt.date.fromisoformat(day)
    except ValueError:
        raise ToolInputError(f"unknown flight option {option_id}") from None
    for s in data.flights.schedules:
        if s.id == schedule_id and _operates(s, date):
            return flight_option(data, s, date)
    raise ToolInputError(f"unknown flight option {option_id}")


def _nights(check_in: dt.date, check_out: dt.date) -> list[dt.date]:
    return [check_in + dt.timedelta(days=i) for i in range((check_out - check_in).days)]


def _available(s: Stay, nights: list[dt.date]) -> bool:
    return all(s.available_from <= n < s.available_to and n not in s.blackout_dates for n in nights)


def stay_option(s: Stay, check_in: dt.date, check_out: dt.date, guests: int = 1) -> StayOption:
    nightly = [
        _round_dollar(s.nightly_base_cents * (s.weekend_multiplier if n.isoweekday() in (5, 6) else 1))
        for n in _nights(check_in, check_out)
    ]
    return StayOption(
        id=f"{s.id}@{check_in.isoformat()}/{check_out.isoformat()}",
        stay_id=s.id,
        name=s.name,
        city=s.city,
        neighbourhood=s.neighbourhood,
        type=s.type,
        rating=s.rating,
        minutes_to_center=s.minutes_to_center,
        features=s.features,
        unknown_features=s.unknown_features,
        check_in_from=s.check_in_from,
        check_in_until=s.check_in_until,
        check_out_by=s.check_out_by,
        max_guests_per_room=s.max_guests_per_room,
        check_in=check_in,
        check_out=check_out,
        nightly_cents=nightly,
        rooms=-(-guests // s.max_guests_per_room),
    )


def search_stays(
    data: MockData, city: str, check_in: dt.date, check_out: dt.date, guests: int,
    max_nightly_cents: int | None = None, required_features: list[StayFeature] | None = None,
    neighbourhood: str | None = None, type: StayType | None = None,
) -> list[StayOption]:
    nights = _nights(check_in, check_out)
    if not nights or guests < 1:
        raise ToolInputError("check_out must be after check_in and guests at least 1")
    found = []
    for s in data.stays.values():
        if s.city != city or not _available(s, nights):
            continue
        if required_features and not set(required_features) <= set(s.features):
            continue
        if neighbourhood and s.neighbourhood != neighbourhood:
            continue
        if type and s.type != type:
            continue
        option = stay_option(s, check_in, check_out, guests)
        if max_nightly_cents is not None and max(option.nightly_cents) > max_nightly_cents:
            continue
        found.append(option)
    found.sort(key=lambda o: (sum(o.nightly_cents) * o.rooms, o.id))
    return found[:LIMIT]


def get_stay(data: MockData, option_id: str, guests: int = 1) -> StayOption:
    stay_id, _, span = option_id.partition("@")
    start, _, end = span.partition("/")
    try:
        check_in, check_out = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except ValueError:
        raise ToolInputError(f"unknown stay option {option_id}") from None
    stay = data.stays.get(stay_id)
    nights = _nights(check_in, check_out)
    if stay is None or not nights or not _available(stay, nights):
        raise ToolInputError(f"unknown or unavailable stay option {option_id}")
    return stay_option(stay, check_in, check_out, guests)


def search_activities(
    data: MockData, city: str, date: dt.date | None = None, tags: list[InterestTag] | None = None,
    neighbourhood: str | None = None, step_free_only: bool = False,
) -> list[Activity]:
    found = []
    for a in data.activities.values():
        if a.city != city:
            continue
        if date and str(date.isoweekday()) not in (a.opening_hours or {}):
            continue
        if tags and not set(tags) & set(a.tags):
            continue
        if neighbourhood and a.neighbourhood != neighbourhood:
            continue
        if step_free_only and not a.step_free:
            continue
        found.append(a)
    found.sort(key=lambda a: (a.price_cents_per_person, a.id))
    return found[:LIMIT]


def get_activity(data: MockData, activity_id: str) -> Activity:
    activity = data.activities.get(activity_id)
    if activity is None:
        raise ToolInputError(f"unknown activity {activity_id}")
    return activity


def lookup_place(data: MockData, query: str) -> list[dict]:
    q = query.strip().casefold()
    matches = [
        p for p in data.places.values()
        if q and (q in p.city.casefold() or p.city.casefold() in q or q == p.code.casefold() or q in [a.casefold() for a in p.airports])
    ]
    return [{"code": p.code, "city": p.city, "country": p.country, "airports": p.airports} for p in matches[:5]]


def travel_time(data: MockData, city: str, from_neighbourhood: str, to_neighbourhood: str) -> dict:
    place = data.places.get(city)
    if place is None:
        raise ToolInputError(f"unknown city {city}")
    for name in (from_neighbourhood, to_neighbourhood):
        if name not in place.neighbourhoods:
            raise ToolInputError(f"unknown neighbourhood {name}")
    return {"minutes": data.minutes_between(city, from_neighbourhood, to_neighbourhood)}
