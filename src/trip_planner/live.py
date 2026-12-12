"""Live flights and hotels from SerpApi (Google Flights and Google Hotels).

Results are converted into the same structures as the mock data, so the search
tools, checks and negotiation work unchanged. Activities and daily spending stay
sample estimates.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from pydantic import TypeAdapter

from .data import FlightFile, FlightSchedule, MockData, Place, Stay
from .models import StayFeature, StayType, TripBrief

URL = "https://serpapi.com/search.json"
KEY_ENV = "SERPAPI_API_KEY"
TTL_MINUTES = {"google_flights": 15, "google_hotels": 60}


class LiveDataError(Exception):
    pass


def http_get(params: dict, api_key: str) -> dict:
    # The URL holds the key, so it must never appear in an error or a log.
    url = f"{URL}?{urllib.parse.urlencode({**params, 'api_key': api_key})}"
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        try:
            message = json.load(e).get("error", "")
        except ValueError:
            message = ""
        raise LiveDataError(f"SerpApi returned {e.code}: {message}".replace(api_key, "***")) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise LiveDataError(f"could not read from SerpApi: {getattr(e, 'reason', type(e).__name__)}") from None


class SerpApi:
    def __init__(self, api_key: str, conn: sqlite3.Connection, fetch: Callable[[dict, str], dict] = http_get):
        self.api_key, self.conn, self.fetch = api_key, conn, fetch
        self.searches = 0

    def search(self, params: dict) -> dict:
        engine = params["engine"]
        query = json.dumps(params, sort_keys=True)
        digest = hashlib.sha256(query.encode()).hexdigest()
        now = dt.datetime.now(dt.UTC)
        self.conn.execute("DELETE FROM search_cache WHERE expires_at <= ?", (now.isoformat(),))
        row = self.conn.execute(
            "SELECT response_json FROM search_cache WHERE provider = ? AND query_hash = ?", (engine, digest)
        ).fetchone()
        if row:
            return json.loads(row[0])
        response = self.fetch(params, self.api_key)
        self.searches += 1
        error = response.get("error")
        if error and "hasn't returned any results" not in error:
            raise LiveDataError(f"SerpApi: {error}")
        expires = now + dt.timedelta(minutes=TTL_MINUTES[engine])
        self.conn.execute(
            "INSERT OR REPLACE INTO search_cache VALUES (?, ?, ?, ?, ?, ?)",
            (engine, digest, query, json.dumps(response), now.isoformat(), expires.isoformat()),
        )
        return response


def with_world_places(data: MockData, path: Path) -> MockData:
    """Add the world city list. Sample cities keep their neighbourhoods and gain coordinates."""
    world = TypeAdapter(list[Place]).validate_json(path.read_text(encoding="utf-8"))
    places = {p.code: p for p in world}
    for code, place in data.places.items():
        known = places.get(code)
        places[code] = place.model_copy(
            update={"latitude": known.latitude, "longitude": known.longitude} if known else {}
        )
    return dataclasses.replace(data, places=places)


def parse_flights(response: dict, date: dt.date) -> list[FlightSchedule]:
    found: dict[str, FlightSchedule] = {}
    for item in response.get("best_flights", []) + response.get("other_flights", []):
        legs, price = item.get("flights") or [], item.get("price")
        if not legs or not price:
            continue
        try:
            first, last = legs[0]["departure_airport"], legs[-1]["arrival_airport"]
            departs = dt.datetime.strptime(first["time"], "%Y-%m-%d %H:%M")
            arrives = dt.datetime.strptime(last["time"], "%Y-%m-%d %H:%M")
            numbers = [leg["flight_number"].replace(" ", "") for leg in legs]
            if departs.date() != date:
                continue
            schedule = FlightSchedule(
                id="LV-" + "-".join(numbers),
                carrier=legs[0]["airline"],
                flight_numbers=numbers,
                origin=first["id"],
                destination=last["id"],
                depart_time=departs.strftime("%H:%M"),
                arrive_time=arrives.strftime("%H:%M"),
                arrive_day_offset=(arrives.date() - departs.date()).days,
                duration_min=item["total_duration"],
                stops=len(legs) - 1,
                stop_airports=[x["id"] for x in item.get("layovers", [])],
                days_of_week=[1, 2, 3, 4, 5, 6, 7],
                valid_from=date,
                valid_to=date,
                base_fare_cents=round(price * 100),
            )
        except (KeyError, ValueError, TypeError):
            continue  # skip a result that lacks a needed field
        if schedule.id not in found or schedule.base_fare_cents < found[schedule.id].base_fare_cents:
            found[schedule.id] = schedule
    return list(found.values())


def _clock(text: str | None, default: str) -> str:
    try:
        return dt.datetime.strptime(" ".join(text.split()), "%I:%M %p").strftime("%H:%M")
    except (AttributeError, ValueError):
        return default


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _stay_type(item: dict) -> StayType:
    name = item["name"].casefold()
    if item.get("type") == "vacation rental" or "apartment" in name:
        return StayType.apartment
    if "hostel" in name:
        return StayType.hostel
    if "guest house" in name or "guesthouse" in name or "pensão" in name:
        return StayType.guesthouse
    return StayType.hotel


def _features(amenities: list[str]) -> list[StayFeature]:
    found = set()
    for text in (a.casefold() for a in amenities):
        if "wi-fi" in text:
            found.add(StayFeature.wifi)
        if "breakfast" in text and "($)" not in text:
            found.add(StayFeature.breakfast)
        if "air condition" in text:
            found.add(StayFeature.air_conditioning)
        if "kitchen" in text:
            found.add(StayFeature.kitchen)
        if "elevator" in text:
            found.add(StayFeature.elevator)
        if "24-hour front desk" in text or "24-hour reception" in text:
            found.add(StayFeature.reception_24h)
    return sorted(found)


def parse_hotels(response: dict, place: Place, available_from: dt.date, available_to: dt.date) -> list[Stay]:
    found: dict[str, Stay] = {}
    for item in response.get("properties", []):
        rate = item.get("rate_per_night") or {}
        price = rate.get("extracted_lowest") or rate.get("extracted_before_taxes_fees")
        gps, rating, name = item.get("gps_coordinates"), item.get("overall_rating"), item.get("name")
        if not (price and gps and rating and name) or place.latitude is None:
            continue
        km = _km((place.latitude, place.longitude), (gps["latitude"], gps["longitude"]))
        features = _features(item.get("amenities", []))
        key = item.get("property_token") or name
        stay = Stay(
            id="LH-" + hashlib.sha1(key.encode()).hexdigest()[:10],
            name=name,
            city=place.code,
            neighbourhood=place.city,
            type=_stay_type(item),
            rating=min(float(rating), 5),
            minutes_to_center=max(1, round(km * 4)),  # rough city travel speed
            features=features,
            # The amenity list is not complete, so a missing amenity is unknown rather than absent.
            unknown_features=[f for f in StayFeature if f not in features],
            check_in_from=_clock(item.get("check_in_time"), "15:00"),
            check_in_until=None,
            check_out_by=_clock(item.get("check_out_time"), "11:00"),
            max_guests_per_room=2,
            nightly_base_cents=round(price * 100),
            weekend_multiplier=1.0,
            available_from=available_from,
            available_to=available_to,
            blackout_dates=[],
        )
        found.setdefault(stay.id, stay)
    return list(found.values())


def load_live(base: MockData, brief: TripBrief, client: SerpApi) -> MockData:
    """Search flights both ways and hotels for one trip."""
    schedules: list[FlightSchedule] = []
    for origin, destination, date in (
        (brief.origin, brief.destination, brief.depart_date),
        (brief.destination, brief.origin, brief.return_date),
    ):
        response = client.search({
            "engine": "google_flights",
            "type": 2,  # one way
            "departure_id": ",".join(base.airports_of(origin)),
            "arrival_id": ",".join(base.airports_of(destination)),
            "outbound_date": date.isoformat(),
            "adults": 1,  # so that the price is per person
            "currency": "USD",
            "hl": "en",
        })
        schedules += parse_flights(response, date)

    place = base.places[brief.destination]
    nights = (brief.return_date - brief.depart_date).days
    check_in = brief.depart_date + dt.timedelta(days=1 if nights > 1 else 0)  # most long flights land next day
    response = client.search({
        "engine": "google_hotels",
        "q": f"hotels in {place.city}",
        "check_in_date": check_in.isoformat(),
        "check_out_date": brief.return_date.isoformat(),
        "adults": min(2, brief.travellers.total),
        "currency": "USD",
        "hl": "en",
    })
    stays = parse_hotels(response, place, brief.depart_date, brief.return_date)

    fetched = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    return dataclasses.replace(
        base,
        flights=FlightFile(weekend_days=[], weekend_multiplier=1.0, schedules=schedules),
        stays={s.id: s for s in stays},
        source_note=(
            f"Flight and hotel prices are from Google Flights and Google Hotels via SerpApi, read around {fetched}. "
            "Activities and daily spending are sample estimates."
        ),
    )
