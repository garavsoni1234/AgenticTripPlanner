"""Costs, activity trimming and hard checks (SPEC sections 7.1-7.3)."""

from __future__ import annotations

import datetime as dt

from .data import MockData
from .models import (
    ActivityPlan,
    Candidate,
    Constraint,
    ConstraintKind,
    CostBreakdown,
    DayPlan,
    DroppedItem,
    FlightOption,
    Leg,
    PlannedItem,
    StayFeature,
    StayOption,
    TripBrief,
    Unverified,
    Violation,
)
from .tools import mock

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"

ARRIVAL_BUFFER = 120
DEPARTURE_BUFFER = 180
CHECK_IN_BUFFER = 60


def minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def clock(total: int) -> str:
    return f"{total // 60 % 24:02d}:{total % 60:02d}"


def kept_items(plan: ActivityPlan) -> list[tuple[dt.date, PlannedItem]]:
    return [(d.date, i) for d in plan.days for i in d.items]


def trim_plan(
    plan: ActivityPlan, outbound: FlightOption, inbound: FlightOption, data: MockData
) -> tuple[ActivityPlan, list[DroppedItem], list[Unverified]]:
    arrival, departure = outbound.arrive_date, inbound.depart_date
    dropped: list[DroppedItem] = []
    unverified: list[Unverified] = []
    days: list[DayPlan] = []
    for day in sorted(plan.days, key=lambda d: d.date):
        kept: list[PlannedItem] = []
        previous = None  # (end minute, neighbourhood)
        for item in sorted(day.items, key=lambda i: (i.start, i.activity_id)):
            activity = data.activities[item.activity_id]
            start = minutes(item.start)
            end = start + activity.duration_min
            reason = None
            if not arrival <= day.date <= departure:
                reason = "outside your travel dates"
            elif activity.opening_hours is not None and not any(
                minutes(a) <= start and end <= minutes(b)
                for a, b in activity.opening_hours.get(str(day.date.isoweekday()), [])
            ):
                reason = "closed at that time"
            elif day.date == arrival and start < minutes(outbound.arrive_time) + ARRIVAL_BUFFER:
                reason = "too soon after your arrival"
            elif day.date == departure and end > minutes(inbound.depart_time) - DEPARTURE_BUFFER:
                reason = "too close to your return flight"
            elif previous and start < previous[0] + data.minutes_between(
                activity.city, previous[1], activity.neighbourhood
            ):
                reason = "overlaps the previous activity or travel time"
            if reason:
                dropped.append(DroppedItem(activity_id=item.activity_id, date=day.date, reason=reason))
                continue
            if activity.opening_hours is None:
                unverified.append(
                    Unverified(
                        constraint_id="OPENING", target_option_id=plan.plan_id, field="opening_hours",
                        message=f"opening hours of {activity.name} on {day.date}",
                    )
                )
            kept.append(item)
            previous = (end, activity.neighbourhood)
        if kept:
            days.append(DayPlan(date=day.date, items=kept))
    return plan.model_copy(update={"days": days}), dropped, unverified


def cost_breakdown(
    brief: TripBrief, data: MockData, outbound: FlightOption, inbound: FlightOption,
    stay: StayOption, plan: ActivityPlan,
) -> CostBreakdown:
    travellers = brief.travellers.total
    rooms = -(-travellers // stay.max_guests_per_room)
    flights = (outbound.fare_cents_per_person + inbound.fare_cents_per_person) * travellers
    stay_cost = sum(stay.nightly_cents) * rooms
    activities = sum(data.activities[i.activity_id].price_cents_per_person for _, i in kept_items(plan)) * travellers
    nights = max((brief.return_date - outbound.arrive_date).days, 0)
    daily = (
        data.places[brief.destination].daily_spend_cents_per_person * travellers * nights
        if brief.include_daily_spend else 0
    )
    total = flights + stay_cost + activities + daily
    return CostBreakdown(
        flights_cents=flights, stay_cents=stay_cost, activities_cents=activities, daily_spend_cents=daily,
        total_cents=total, budget_cents=brief.budget_cents, remaining_cents=brief.budget_cents - total,
    )


def _legs(c: Constraint, outbound, inbound) -> list[FlightOption]:
    chosen = []
    if c.leg in (Leg.outbound, Leg.both) and outbound:
        chosen.append(outbound)
    if c.leg in (Leg.inbound, Leg.both) and inbound:
        chosen.append(inbound)
    return chosen


def stay_feature_status(stay: StayOption, tag: str) -> str:
    feature = StayFeature(tag)
    if feature in stay.features:
        return PASS
    return UNKNOWN if feature in stay.unknown_features else FAIL


def activity_access_status(items, data: MockData) -> str:
    flags = [data.activities[i.activity_id].step_free for _, i in items]
    if any(f is False for f in flags):
        return FAIL
    return UNKNOWN if any(f is None for f in flags) else PASS


def rule_status(
    c: Constraint, outbound: FlightOption | None, inbound: FlightOption | None,
    stay: StayOption | None, items: list, data: MockData,
) -> str:
    """pass, fail or unknown. Parts that are None are not judged."""
    k = c.kind
    if k == ConstraintKind.earliest_departure:
        return PASS if all(f.depart_time >= c.time for f in _legs(c, outbound, inbound)) else FAIL
    if k == ConstraintKind.latest_arrival:
        return PASS if all(f.arrive_time <= c.time for f in _legs(c, outbound, inbound)) else FAIL
    if k == ConstraintKind.max_stops:
        return PASS if all(f.stops <= c.number for f in _legs(c, outbound, inbound)) else FAIL
    if k == ConstraintKind.must_include_activity:
        found = any(i.activity_id == c.tag or c.tag in data.activities[i.activity_id].tags for _, i in items)
        return PASS if found else FAIL
    if k == ConstraintKind.accessibility:
        parts = [activity_access_status(items, data)]
        if stay:
            parts.append(stay_feature_status(stay, c.tag))
        return FAIL if FAIL in parts else UNKNOWN if UNKNOWN in parts else PASS
    if stay is None:
        return PASS
    if k == ConstraintKind.stay_feature:
        return stay_feature_status(stay, c.tag)
    if k == ConstraintKind.stay_type:
        return PASS if stay.type == c.tag else FAIL
    if k == ConstraintKind.max_minutes_to_center:
        return PASS if stay.minutes_to_center <= c.number else FAIL
    if k == ConstraintKind.min_stay_rating:
        return PASS if stay.rating >= c.number else FAIL
    raise ValueError(f"unhandled constraint kind {k}")


def check_candidate(
    brief: TripBrief, data: MockData, outbound: FlightOption, inbound: FlightOption,
    stay: StayOption, plan: ActivityPlan, cost: CostBreakdown,
) -> tuple[list[Violation], list[Unverified]]:
    violations: list[Violation] = []
    unverified: list[Unverified] = []
    items = kept_items(plan)

    def violate(cid, agent, target, message, **evidence):
        violations.append(Violation(
            constraint_id=cid, target_agent=agent, target_option_id=target, message=message, evidence=evidence))

    def unknown(cid, target, field, message):
        unverified.append(Unverified(constraint_id=cid, target_option_id=target, field=field, message=message))

    if cost.total_cents > brief.budget_cents:
        violate("H-BUDGET", "flight", None, "Over budget.", over_budget_cents=cost.total_cents - brief.budget_cents)
    if outbound.depart_date != brief.depart_date:
        violate("H-DATES", "flight", outbound.id, f"{outbound.id} does not leave on {brief.depart_date}.")
    if inbound.depart_date != brief.return_date:
        violate("H-DATES", "flight", inbound.id, f"{inbound.id} does not leave on {brief.return_date}.")

    for c in brief.hard:
        k = c.kind
        if k in (ConstraintKind.earliest_departure, ConstraintKind.latest_arrival, ConstraintKind.max_stops):
            for f in _legs(c, outbound, inbound):
                legs = (f, None) if f is outbound else (None, f)
                if rule_status(c, *legs, None, [], data) == FAIL:
                    violate(c.id, "flight", f.id, f"{f.carrier} {'/'.join(f.flight_numbers)} breaks {c.label}.")
        elif k == ConstraintKind.must_include_activity:
            if rule_status(c, None, None, None, items, data) == FAIL:
                violate(c.id, "activity", plan.plan_id, f"Plan {plan.plan_id} breaks {c.label}.")
        elif k == ConstraintKind.accessibility:
            # An unconfirmed accessibility fact counts as failing (SPEC 7.2).
            status = stay_feature_status(stay, c.tag)
            if status != PASS:
                text = f"{stay.name} breaks {c.label}." if status == FAIL else f"Step-free access not confirmed for {stay.name}."
                violate(c.id, "stay", stay.id, text)
            status = activity_access_status(items, data)
            if status != PASS:
                text = (f"Plan {plan.plan_id} breaks {c.label}." if status == FAIL
                        else f"Step-free access not confirmed for plan {plan.plan_id}.")
                violate(c.id, "activity", plan.plan_id, text)
        else:
            status = rule_status(c, None, None, stay, [], data)
            if status == FAIL:
                violate(c.id, "stay", stay.id, f"{stay.name} breaks {c.label}.")
            elif status == UNKNOWN:
                unknown(c.id, stay.id, str(c.tag), f"{c.label} at {stay.name}")

    if StayFeature.reception_24h not in stay.features:
        if stay.check_in_until is None or StayFeature.reception_24h in stay.unknown_features:
            unknown("S1", stay.id, "check_in_until",
                    f"check-in closing time at {stay.name}; you arrive at {outbound.arrive_time}")
        elif minutes(outbound.arrive_time) + CHECK_IN_BUFFER > minutes(stay.check_in_until):
            violate(
                "S1", "stay", stay.id,
                f"Arrival {outbound.arrive_time} + 60 min is after check-in closes at {stay.check_in_until} "
                f"at {stay.name}. Prefer a stay with 24h reception or later check-in.",
                arrival=outbound.arrive_time, check_in_until=stay.check_in_until,
            )
    try:
        mock.get_stay(data, stay.id)
    except Exception:
        violate("S2", "stay", stay.id, f"{stay.name} is not available for those nights.")
    for f in (outbound, inbound):
        try:
            mock.get_flight(data, f.id)
        except Exception:
            violate("S2", "flight", f.id, f"{f.id} does not operate on that date.")
    if (brief.return_date - outbound.arrive_date).days < 1:
        violate("S3", "flight", outbound.id, f"{outbound.id} leaves no night at the destination.")
    if (brief.return_date, inbound.depart_time) <= (outbound.arrive_date, outbound.arrive_time):
        violate("S4", "flight", inbound.id, "The return flight leaves before you arrive.")
    for f, a, b in ((outbound, brief.origin, brief.destination), (inbound, brief.destination, brief.origin)):
        if f.origin not in data.airports_of(a) or f.destination not in data.airports_of(b):
            violate("S5", "flight", f.id, f"{f.id} is on the wrong route.")
    return violations, unverified


def evaluate(
    brief: TripBrief, data: MockData, outbound: FlightOption, inbound: FlightOption,
    stay_id: str, plan: ActivityPlan,
) -> Candidate:
    stay = mock.stay_option(data.stays[stay_id], outbound.arrive_date, brief.return_date, brief.travellers.total)
    trimmed, dropped, unverified = trim_plan(plan, outbound, inbound, data)
    cost = cost_breakdown(brief, data, outbound, inbound, stay, trimmed)
    violations, more = check_candidate(brief, data, outbound, inbound, stay, trimmed, cost)
    return Candidate(
        id=f"{outbound.id}|{inbound.id}|{stay.id}|{plan.plan_id}",
        outbound=outbound, inbound=inbound, stay=stay, plan=trimmed, dropped=dropped, cost=cost,
        violations=violations, unverified=unverified + more, feasible=not violations,
    )
