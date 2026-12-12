"""Turn option IDs and cents in the agents' free text into names and dollars."""

from __future__ import annotations

import re

from .data import MockData
from .scoring import money

_FLIGHT = re.compile(r"\bFL-[A-Z0-9]+(?:@\d{4}-\d{2}-\d{2})?")
_STAY = re.compile(r"\bST-[A-Z0-9-]*[A-Z0-9]")
_ACTIVITY = re.compile(r"\bAC-[A-Z0-9-]*[A-Z0-9]")
_CENTS = re.compile(r"(?<![\w$.-])(\d[\d,]*)\s+cents?\b")
_BARE_CENTS = re.compile(r"(?<![\w$,.-])\d{5,7}(?![\w,-]|\.\d)")


def plain(text: str, data: MockData) -> str:
    def flight(m: re.Match) -> str:
        schedule_id = m.group().partition("@")[0]
        for s in data.flights.schedules:
            if s.id == schedule_id:
                return f"{s.carrier} {'/'.join(s.flight_numbers)}"
        return m.group()

    def stay(m: re.Match) -> str:
        found = data.stays.get(m.group())
        return found.name if found else m.group()

    def activity(m: re.Match) -> str:
        found = data.activities.get(m.group())
        return found.name if found else m.group()

    text = _FLIGHT.sub(flight, text)
    text = _STAY.sub(stay, text)
    text = _ACTIVITY.sub(activity, text)
    text = _CENTS.sub(lambda m: money(int(m.group(1).replace(",", ""))), text)
    return _BARE_CENTS.sub(lambda m: money(int(m.group())), text)
