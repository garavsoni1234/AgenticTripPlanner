"""Scoring, selection and trade-off text (SPEC sections 7.4-7.6)."""

from __future__ import annotations

from .constraints import PASS, UNKNOWN, kept_items, minutes, rule_status
from .data import MockData
from .models import (
    Candidate,
    Compromise,
    CompromiseSource,
    Criterion,
    Pace,
    ScoreBreakdown,
    TripBrief,
)

CRITERION_WORDS = {
    Criterion.cost: "price",
    Criterion.travel_time: "travel time",
    Criterion.flight_times: "flight times",
    Criterion.stay_location: "location",
    Criterion.stay_comfort: "hotel comfort",
    Criterion.interests: "match with your interests",
    Criterion.pace: "pace",
}
PACE_HOURS = {Pace.relaxed: 3, Pace.moderate: 5, Pace.packed: 8}


def money(cents: int) -> str:
    return f"${(abs(cents) + 50) // 100:,}"


def weights(priorities: list[Criterion]) -> dict[Criterion, float]:
    return {c: (7 - i) / 28 for i, c in enumerate(priorities)}


def _duration(c: Candidate) -> int:
    return c.outbound.duration_min + c.inbound.duration_min


def _stops(c: Candidate) -> int:
    return c.outbound.stops + c.inbound.stops


def _leg_comfort(f) -> float:
    score = 1.0
    if not "08:00" <= f.depart_time <= "22:30":
        score -= 0.5
    if not "07:00" <= f.arrive_time <= "23:00":
        score -= 0.5
    return max(0.0, score - 0.25 * f.stops)


def _interests(c: Candidate, brief: TripBrief, data: MockData) -> float:
    if not brief.interests:
        return 1.0
    covered = {t for _, i in kept_items(c.plan) for t in data.activities[i.activity_id].tags}
    return len(set(brief.interests) & covered) / len(set(brief.interests))


def _pace(c: Candidate, brief: TripBrief, data: MockData) -> float:
    full_days = (brief.return_date - c.outbound.arrive_date).days - 1
    if full_days < 1:
        return 1.0
    hours = {d.date: sum(data.activities[i.activity_id].duration_min for i in d.items) / 60 for d in c.plan.days}
    target = PACE_HOURS[brief.pace]
    misses = []
    for offset in range(1, full_days + 1):
        day = c.outbound.arrive_date.fromordinal(c.outbound.arrive_date.toordinal() + offset)
        misses.append(min(1.0, abs(hours.get(day, 0) - target) / target))
    return 1 - sum(misses) / len(misses)


def _normalise(value: float, values: list[float]) -> float:
    low, high = min(values), max(values)
    return 1.0 if high == low else (high - value) / (high - low)


def score_pool(
    pool: list[Candidate], brief: TripBrief, data: MockData, criteria_weight: float = 0.7
) -> list[Candidate]:
    """Return the same candidates with scores, normalised over this pool."""
    if not pool:
        return []
    totals = [c.cost.total_cents for c in pool]
    durations = [_duration(c) for c in pool]
    distances = [c.stay.minutes_to_center for c in pool]
    w = weights(brief.priorities)
    scored = []
    for c in pool:
        sub = {
            Criterion.cost: _normalise(c.cost.total_cents, totals),
            Criterion.travel_time: _normalise(_duration(c), durations),
            Criterion.flight_times: (_leg_comfort(c.outbound) + _leg_comfort(c.inbound)) / 2,
            Criterion.stay_location: _normalise(c.stay.minutes_to_center, distances),
            Criterion.stay_comfort: c.stay.rating / 5,
            Criterion.interests: _interests(c, brief, data),
            Criterion.pace: _pace(c, brief, data),
        }
        criteria = sum(w[k] * sub[k] for k in w)
        met, missed = [], []
        total_weight = got = 0
        for index, soft in enumerate(brief.soft):
            value = len(brief.soft) - index
            total_weight += value
            if rule_status(soft, c.outbound, c.inbound, c.stay, kept_items(c.plan), data) == PASS:
                got += value
                met.append(soft.id)
            else:
                missed.append(soft.id)
        preference = got / total_weight if total_weight else 1.0
        score = ScoreBreakdown(
            subscores=sub, weights=w, criteria_score=criteria, preference_score=preference,
            total=criteria_weight * criteria + (1 - criteria_weight) * preference,
            soft_met=met, soft_missed=missed,
        )
        scored.append(c.model_copy(update={"score": score}))
    return sorted(scored, key=rank_key)


def rank_key(c: Candidate):
    return (-c.score.total, c.cost.total_cents, c.id)


def trip_key(c: Candidate) -> tuple[str, str, str]:
    """Two candidates are distinct if outbound, inbound or stay differ."""
    return (c.outbound.id, c.inbound.id, c.stay.stay_id)


def select(scored: list[Candidate], brief: TripBrief, limit: int = 3) -> list[tuple[str, Candidate]]:
    """(label, candidate) pairs: balanced, cheapest, best at the top non-cost priority."""
    if not scored:
        return []
    ordered = sorted(scored, key=rank_key)
    first = ordered[0]
    chosen = [("balanced", first)]
    used = {trip_key(first)}

    cheaper = [c for c in ordered if trip_key(c) not in used and c.cost.total_cents < first.cost.total_cents]
    if cheaper and len(chosen) < limit:
        pick = min(cheaper, key=lambda c: (c.cost.total_cents, -c.score.total, c.id))
        chosen.append(("cheapest", pick))
        used.add(trip_key(pick))

    rest = [c for c in ordered if trip_key(c) not in used]
    if rest and len(chosen) < limit:
        criterion = next(p for p in brief.priorities if p != Criterion.cost)
        best = max(rest, key=lambda c: (c.score.subscores[criterion], c.score.total))
        if best.score.subscores[criterion] > first.score.subscores[criterion]:
            chosen.append((f"best {CRITERION_WORDS[criterion]}", best))
        else:
            chosen.append(("runner-up", rest[0]))
    return chosen


def extra_time(delta: int) -> str:
    if delta < 60:
        return f"{delta} extra minutes"
    hours = int(delta / 60 + 0.5)
    return f"{hours} extra hour" + ("" if hours == 1 else "s")


def selection_compromises(letter: str, label: str, other: Candidate, first: Candidate, brief: TripBrief) -> list[Compromise]:
    out: list[Compromise] = []
    saved = first.cost.total_cents - other.cost.total_cents
    longer = _duration(other) - _duration(first)
    more_stops = _stops(other) - _stops(first)
    farther = other.stay.minutes_to_center - first.stay.minutes_to_center

    def add(text, criterion, delta_cents=None, delta_minutes=None):
        out.append(Compromise(text=text, criterion=criterion, delta_cents=delta_cents,
                              delta_minutes=delta_minutes, source=CompromiseSource.selection))

    if saved > 0:
        if longer > 0:
            add(f"Trade-off in {letter}: {extra_time(longer)} of travel to save {money(saved)}.",
                Criterion.travel_time, -saved, longer)
        if more_stops > 0:
            add(f"Trade-off in {letter}: {more_stops} more stop{'s' if more_stops > 1 else ''} to save {money(saved)}.",
                Criterion.flight_times, -saved)
        if farther > 0:
            add(f"Trade-off in {letter}: a {farther}-minute-farther hotel to save {money(saved)}.",
                Criterion.stay_location, -saved, farther)
    elif saved < 0:
        criterion = next((p for p in brief.priorities if p != Criterion.cost
                          and other.score.subscores[p] > first.score.subscores[p]), None)
        if criterion:
            article = "" if criterion == Criterion.flight_times else "a "
            add(f"{letter} costs {money(saved)} more for {article}better {CRITERION_WORDS[criterion]}.",
                criterion, -saved)
    return out


def preference_compromises(c: Candidate, brief: TripBrief, data: MockData) -> tuple[list[Compromise], list[str]]:
    """Missed preferences and trimmed items, plus the 'not checked' lines."""
    out: list[Compromise] = []
    not_checked = list(brief.notes) + [u.message for u in c.unverified]
    for soft in brief.soft:
        status = rule_status(soft, c.outbound, c.inbound, c.stay, kept_items(c.plan), data)
        if status == UNKNOWN:
            not_checked.append(soft.label)
        elif status != PASS:
            out.append(Compromise(text=f"Did not meet preference: {soft.label}.", source=CompromiseSource.preference))
    for d in c.dropped:
        name = data.activities[d.activity_id].name
        out.append(Compromise(text=f"Dropped {name} on {d.date}: {d.reason}.", source=CompromiseSource.trimming))
    return out, not_checked


__all__ = ["minutes", "money", "score_pool", "select", "selection_compromises", "preference_compromises", "weights"]
