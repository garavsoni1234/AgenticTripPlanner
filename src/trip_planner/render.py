"""Terminal output and Markdown export (SPEC section 13)."""

from __future__ import annotations

from .data import MockData
from .models import (
    CompromiseSource,
    Itinerary,
    NegotiationResult,
    StayOption,
    TripBrief,
)
from .plain import plain
from .scoring import money

TYPE_WORDS = {"boutique_hotel": "boutique hotel"}


def city(data: MockData, code: str) -> str:
    place = data.places.get(code)
    return place.city if place else code


def type_words(stay: StayOption) -> str:
    return TYPE_WORDS.get(stay.type, str(stay.type))


def departure_bucket(hhmm: str) -> str:
    hour = int(hhmm[:2])
    return "night" if hour < 5 else "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"


def stops_words(stops: int) -> str:
    return {0: "nonstop", 1: "one stop", 2: "two stops"}.get(stops, f"{stops} stops")


def flight_phrase(it: Itinerary) -> str:
    outbound = it.candidate.outbound
    if outbound.stops == 0:
        return f"{departure_bucket(outbound.depart_time)} departure"
    return stops_words(outbound.stops)


def option_lines(itineraries: list[Itinerary]) -> list[str]:
    heads = [f"Option {i.letter} ({i.label})" for i in itineraries]
    width = max(map(len, heads), default=0)
    return [
        f"{head:<{width}}   {money(i.candidate.cost.total_cents)}   "
        f"{flight_phrase(i)}, {type_words(i.candidate.stay)} in {i.candidate.stay.neighbourhood}"
        for head, i in zip(heads, itineraries)
    ]


def options_block(itineraries: list[Itinerary]) -> str:
    lines = option_lines(itineraries)
    for it in itineraries:
        for c in it.compromises:
            prefix = "" if c.source == CompromiseSource.selection else f"{it.letter}: "
            lines.append(prefix + c.text)
    not_checked = dict.fromkeys(n for it in itineraries for n in it.not_checked)
    lines += [f"Not checked: {n}" for n in not_checked]
    lines += list(dict.fromkeys(it.source_note for it in itineraries if it.source_note))
    return "\n".join(lines)


def collision_block(result: NegotiationResult) -> str:
    lines = [result.message or "No plan meets every hard requirement."]
    lines += [f"- {c.explanation}" for c in result.collisions]
    options = relax_options(result)
    if options:
        lines.append("Ways to relax:")
        lines += [f"  {n}. {o.description}" for n, o in enumerate(options, 1)]
    return "\n".join(lines)


def relax_options(result: NegotiationResult) -> list:
    unique = {}
    for collision in result.collisions:
        for option in collision.relax_options:
            unique.setdefault(option.description, option)
    return list(unique.values())


def result_block(result: NegotiationResult) -> str:
    if not result.itineraries:
        if result.collisions:
            return collision_block(result)
        return result.message or "No options to show."
    block = options_block(result.itineraries)
    return f"{block}\n{result.message}" if result.message else block


def brief_fields(brief: TripBrief, data: MockData) -> dict[str, str]:
    travellers = f"{brief.travellers.adults} adult(s)"
    if brief.travellers.children:
        travellers += f", {brief.travellers.children} child(ren)"
    budget = money(brief.budget_cents)
    budget += " including daily spending" if brief.include_daily_spend else " excluding daily spending"
    return {
        "Route": f"{city(data, brief.origin)} to {city(data, brief.destination)}",
        "Dates": f"{brief.depart_date} to {brief.return_date}",
        "Travellers": travellers,
        "Budget": budget,
        "Pace": str(brief.pace),
        "Interests": ", ".join(brief.interests) or "none given",
        "Priorities": ", ".join(brief.priorities[:3]),
        "Requirements": "; ".join(c.label for c in brief.hard) or "none",
        "Preferences": "; ".join(c.label for c in brief.soft) or "none",
        "Notes": "; ".join(brief.notes) or "none",
    }


def brief_summary(brief: TripBrief, data: MockData) -> str:
    return "\n".join(f"{k + ':':<14}{v}" for k, v in brief_fields(brief, data).items())


def brief_diff(old: TripBrief, new: TripBrief, data: MockData) -> str:
    a, b = brief_fields(old, data), brief_fields(new, data)
    lines = [f"{k}: {a[k]} -> {b[k]}" for k in a if a[k] != b[k]]
    return "\n".join(lines) or "No changes."


def duration(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m"


def day_items(it: Itinerary, data: MockData) -> list[tuple[str, list[str]]]:
    days = []
    for day in it.candidate.plan.days:
        items = []
        for item in day.items:
            a = data.activities[item.activity_id]
            start = int(item.start[:2]) * 60 + int(item.start[3:])
            end = start + a.duration_min
            items.append(
                f"{item.start}-{end // 60 % 24:02d}:{end % 60:02d} {a.name} ({a.neighbourhood}) "
                f"{money(a.price_cents_per_person)}")
        days.append((f"{day.date:%A} {day.date}", items))
    return days


def day_lines(it: Itinerary, data: MockData) -> list[str]:
    lines = []
    for heading, items in day_items(it, data):
        lines.append(f"#### {heading}")
        lines += [f"- {text}" for text in items]
    return lines


def cost_rows(cost) -> list[tuple[str, str]]:
    remaining = money(cost.remaining_cents)
    if cost.remaining_cents < 0:
        remaining = f"-{remaining}"
    return [
        ("Flights", money(cost.flights_cents)),
        ("Stay", money(cost.stay_cents)),
        ("Activities", money(cost.activities_cents)),
        ("Daily spending", money(cost.daily_spend_cents)),
        ("Total", money(cost.total_cents)),
        ("Budget", money(cost.budget_cents)),
        ("Remaining", remaining),
    ]


def flight_line(label: str, f) -> str:
    next_day = " (+1)" if f.arrive_date > f.depart_date else ""
    return (f"{label} {f.depart_date}: {f.carrier} {'/'.join(f.flight_numbers)}, {f.origin} {f.depart_time} → "
            f"{f.destination} {f.arrive_time}{next_day}, {stops_words(f.stops)}, {duration(f.duration_min)}")


def stay_line(s: StayOption) -> str:
    return (f"{s.name}, {type_words(s)} in {s.neighbourhood}, rating {s.rating}, {s.minutes_to_center} min to "
            f"centre, check-in {s.check_in_from}-{s.check_in_until or 'not confirmed'}")


def itinerary_sections(it: Itinerary, brief: TripBrief, data: MockData) -> list[str]:
    c = it.candidate
    lines = [
        f"## Option {it.letter} ({it.label}): {money(c.cost.total_cents)}",
        "### Cost",
        "| Item | Amount |",
        "|---|---|",
        *[f"| {name} | {amount} |" for name, amount in cost_rows(c.cost)],
        "### Flights",
    ]
    for label, f in (("Outbound", c.outbound), ("Return", c.inbound)):
        lines.append("- " + flight_line(label, f))
    lines += [
        "### Stay",
        stay_line(c.stay),
        "### Day by day",
        *day_lines(it, data),
        "### Trade-offs and compromises",
        *([f"- {x.text}" for x in it.compromises] or ["- None"]),
        "### Not checked",
        *([f"- {x}" for x in it.not_checked] or ["- None"]),
    ]
    return lines


def markdown(title: str, status: str, brief: TripBrief, it: Itinerary, data: MockData) -> str:
    t = brief.travellers.total
    lines = [
        f"# {title}: {city(data, brief.origin)} to {city(data, brief.destination)}, "
        f"{brief.depart_date} to {brief.return_date}",
        f"{t} traveller{'s' if t != 1 else ''} · budget {money(brief.budget_cents)} · status {status}",
        "",
        *itinerary_sections(it, brief, data),
        "",
        (it.source_note or "Prices are mock data, not real.")
        + " Check prices, availability, visa, health and entry requirements before booking. "
        "Nothing has been booked or paid.",
    ]
    return "\n".join(lines) + "\n"


def history_line(event: dict, data: MockData | None = None) -> str:
    p, round_, phase, agent, kind = event["payload"], event["round"], event["phase"], event["agent"], event["kind"]
    if kind == "proposal":
        if "outbound" in p:
            text = "proposed " + ", ".join(o["option_id"] for o in p["outbound"][:3] + p["inbound"][:3])
        elif "options" in p:
            text = "proposed " + ", ".join(o["option_id"].partition("@")[0] for o in p["options"])
        else:
            text = "proposed " + ", ".join(x["plan_id"] for x in p["plans"])
    elif kind == "response":
        verb = "accepted" if p["decision"] == "accept" else "rejected"
        text = f"{verb} {p['objection_id']}"
        if p["decision"] == "accept" and p.get("new_rank1"):
            text += f" → {p['new_rank1'].partition('@')[0] if agent == 'stay' else p['new_rank1']}"
        elif p.get("reason"):
            text += f": {p['reason']}"
    elif kind == "objection":
        text = f"{p['id']} to {p['target_agent']}: {p['message']}"
    elif kind == "llm_call":
        text = f"{p['call']} call, {p['input_tokens']} tokens in, {p['output_tokens']} out"
    else:
        text = ", ".join(f"{k}={v}" for k, v in p.items())
    if data is not None:
        text = plain(text, data)
    return f"r{round_} {phase} {agent}: {text}"
