"""All data models (SPEC section 5)."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Cents = Annotated[int, Field(ge=0)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- enums and vocabularies (5.1) ---


class AgentName(StrEnum):
    intake = "intake"
    flight = "flight"
    stay = "stay"
    activity = "activity"
    budget = "budget"
    coordinator = "coordinator"
    checker = "checker"


class Criterion(StrEnum):
    cost = "cost"
    travel_time = "travel_time"
    flight_times = "flight_times"
    stay_location = "stay_location"
    stay_comfort = "stay_comfort"
    interests = "interests"
    pace = "pace"


DEFAULT_PRIORITIES = [
    Criterion.cost,
    Criterion.stay_location,
    Criterion.interests,
    Criterion.flight_times,
    Criterion.travel_time,
    Criterion.stay_comfort,
    Criterion.pace,
]


class Pace(StrEnum):
    relaxed = "relaxed"
    moderate = "moderate"
    packed = "packed"


class ConstraintKind(StrEnum):
    earliest_departure = "earliest_departure"
    latest_arrival = "latest_arrival"
    max_stops = "max_stops"
    stay_feature = "stay_feature"
    stay_type = "stay_type"
    max_minutes_to_center = "max_minutes_to_center"
    min_stay_rating = "min_stay_rating"
    accessibility = "accessibility"
    must_include_activity = "must_include_activity"


class Leg(StrEnum):
    outbound = "outbound"
    inbound = "return"
    both = "both"


class InterestTag(StrEnum):
    food = "food"
    history = "history"
    old_town = "old_town"
    museum = "museum"
    art = "art"
    music = "music"
    nightlife = "nightlife"
    outdoors = "outdoors"
    beach = "beach"
    shopping = "shopping"
    architecture = "architecture"
    viewpoints = "viewpoints"
    tour = "tour"
    family = "family"


class StayFeature(StrEnum):
    step_free = "step_free"
    elevator = "elevator"
    reception_24h = "24h_reception"
    kitchen = "kitchen"
    breakfast = "breakfast"
    wifi = "wifi"
    air_conditioning = "air_conditioning"
    family_rooms = "family_rooms"


class StayType(StrEnum):
    hotel = "hotel"
    boutique_hotel = "boutique_hotel"
    guesthouse = "guesthouse"
    apartment = "apartment"
    hostel = "hostel"


class AccessibilityTag(StrEnum):
    step_free = "step_free"


class ObjectionStatus(StrEnum):
    open = "open"
    accepted = "accepted"
    rejected = "rejected"
    superseded = "superseded"


class Outcome(StrEnum):
    settled = "settled"
    max_rounds = "max_rounds"
    stalemate = "stalemate"
    no_feasible = "no_feasible"
    cost_limit = "cost_limit"
    error = "error"


class Severity(StrEnum):
    hard = "hard"
    soft = "soft"


# --- brief (5.2) ---


class Travellers(Model):
    adults: Annotated[int, Field(ge=1, le=9)]
    children: Annotated[int, Field(ge=0, le=8)] = 0

    @model_validator(mode="after")
    def _total(self):
        if self.adults + self.children > 9:
            raise ValueError("at most 9 travellers")
        return self

    @property
    def total(self) -> int:
        return self.adults + self.children


_LEG_KINDS = {ConstraintKind.earliest_departure, ConstraintKind.latest_arrival, ConstraintKind.max_stops}
HARD_ONLY_KINDS = {ConstraintKind.accessibility, ConstraintKind.must_include_activity}


class Constraint(Model):
    id: str = ""
    kind: ConstraintKind
    leg: Leg | None = None
    time: HHMM | None = None
    number: float | None = None
    tag: str | None = None
    label: Annotated[str, Field(max_length=80)]

    @model_validator(mode="after")
    def _params(self):
        k = self.kind
        if k in _LEG_KINDS and self.leg is None:
            raise ValueError(f"{k} needs leg")
        if k in (ConstraintKind.earliest_departure, ConstraintKind.latest_arrival) and self.time is None:
            raise ValueError(f"{k} needs time")
        if k in (
            ConstraintKind.max_stops,
            ConstraintKind.max_minutes_to_center,
            ConstraintKind.min_stay_rating,
        ):
            if self.number is None or self.number < 0:
                raise ValueError(f"{k} needs a number")
            if k == ConstraintKind.max_stops and self.number != int(self.number):
                raise ValueError("max_stops needs a whole number")
            if k == ConstraintKind.min_stay_rating and self.number > 5:
                raise ValueError("min_stay_rating is 0-5")
        if k in (
            ConstraintKind.stay_feature,
            ConstraintKind.stay_type,
            ConstraintKind.accessibility,
            ConstraintKind.must_include_activity,
        ):
            if not self.tag:
                raise ValueError(f"{k} needs tag")
        vocab = {
            ConstraintKind.stay_feature: StayFeature,
            ConstraintKind.stay_type: StayType,
            ConstraintKind.accessibility: AccessibilityTag,
        }.get(k)
        if vocab and self.tag not in {v.value for v in vocab}:
            raise ValueError(f"unknown tag {self.tag!r} for {k}")
        return self


class TripBrief(Model):
    origin: str
    destination: str
    depart_date: dt.date
    return_date: dt.date
    travellers: Travellers
    budget_cents: Annotated[int, Field(gt=0)]
    include_daily_spend: bool = True
    interests: list[InterestTag] = Field(default_factory=list)
    pace: Pace = Pace.moderate
    priorities: list[Criterion] = Field(default_factory=list)
    hard: list[Constraint] = Field(default_factory=list)
    soft: list[Constraint] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    raw_request: str = ""

    @model_validator(mode="after")
    def _check(self):
        if self.destination == self.origin:
            raise ValueError("destination must differ from origin")
        if self.return_date <= self.depart_date:
            raise ValueError("return_date must be after depart_date")
        if (self.return_date - self.depart_date).days > 30:
            raise ValueError("trips are limited to 30 days")
        if len(set(self.priorities)) != len(self.priorities):
            raise ValueError("priorities must not repeat")
        self.priorities = self.priorities + [c for c in DEFAULT_PRIORITIES if c not in self.priorities]
        if any(c.kind in HARD_ONLY_KINDS for c in self.soft):
            raise ValueError("accessibility and must_include_activity may only be hard")
        self.hard = [c.model_copy(update={"id": f"H{i}"}) for i, c in enumerate(self.hard, 1)]
        self.soft = [c.model_copy(update={"id": f"P{i}"}) for i, c in enumerate(self.soft, 1)]
        return self


class TripBriefDraft(Model):
    """What Intake returns. raw_request is set by code, which keeps the schema smaller."""

    origin: str | None = None
    destination: str | None = None
    depart_date: dt.date | None = None
    return_date: dt.date | None = None
    travellers: Travellers | None = None
    budget_cents: int | None = None
    include_daily_spend: bool | None = None
    interests: list[InterestTag] = Field(default_factory=list)
    pace: Pace | None = None
    priorities: list[Criterion] = Field(default_factory=list)
    hard: list[Constraint] = Field(default_factory=list)
    soft: list[Constraint] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class QuestionField(StrEnum):
    origin = "origin"
    destination = "destination"
    dates = "dates"
    travellers = "travellers"
    budget = "budget"
    priorities = "priorities"
    other = "other"


class IntakeQuestion(Model):
    field: QuestionField
    question: str
    choices: list[str] = Field(default_factory=list)


class IntakeOutput(Model):
    brief: TripBriefDraft
    questions: list[IntakeQuestion] = Field(default_factory=list, max_length=5)


# --- travel options (5.3) ---


class FlightOption(Model):
    id: str
    schedule_id: str
    carrier: str
    flight_numbers: list[str]
    origin: str
    destination: str
    depart_date: dt.date
    depart_time: HHMM
    arrive_date: dt.date
    arrive_time: HHMM
    duration_min: int
    stops: int
    stop_airports: list[str]
    fare_cents_per_person: Cents


class StayOption(Model):
    id: str
    stay_id: str
    name: str
    city: str
    neighbourhood: str
    type: StayType
    rating: float
    minutes_to_center: int
    features: list[StayFeature]
    unknown_features: list[StayFeature] = Field(default_factory=list)
    check_in_from: HHMM
    check_in_until: HHMM | None
    check_out_by: HHMM
    max_guests_per_room: int
    check_in: dt.date
    check_out: dt.date
    nightly_cents: list[Cents]
    rooms: int


class Activity(Model):
    id: str
    name: str
    city: str
    neighbourhood: str
    tags: list[InterestTag]
    duration_min: int
    price_cents_per_person: Cents
    opening_hours: dict[str, list[tuple[HHMM, HHMM]]] | None
    step_free: bool | None


# --- proposals and negotiation messages (5.4) ---


class Specialist(StrEnum):
    flight = "flight"
    stay = "stay"
    activity = "activity"


class RankedOption(Model):
    option_id: str
    rank: int
    rationale: Annotated[str, Field(max_length=200)] = ""


class FlightProposal(Model):
    outbound: list[RankedOption]
    inbound: list[RankedOption]
    notes: str = ""


class StayProposal(Model):
    options: list[RankedOption]
    notes: str = ""


class PlannedItem(Model):
    activity_id: str
    start: HHMM
    note: str | None = None


class DayPlan(Model):
    date: dt.date
    items: list[PlannedItem]


class ActivityPlan(Model):
    plan_id: str
    days: list[DayPlan]
    rank: int


class ActivityProposal(Model):
    plans: list[ActivityPlan]
    notes: str = ""


class ObjectionDraft(Model):
    target_agent: Specialist
    target_option_id: str
    constraint_ref: str | None = None
    criterion: Criterion | None = None
    message: Annotated[str, Field(max_length=300)]
    suggested_change: Annotated[str, Field(max_length=200)] | None = None


class CritiqueOutput(Model):
    objections: list[ObjectionDraft] = Field(default_factory=list)


class Objection(Model):
    id: str
    round: int
    source: AgentName
    severity: Severity
    target_agent: Specialist
    target_option_id: str | None = None
    constraint_ref: str | None = None
    criterion: Criterion | None = None
    message: str
    suggested_change: str | None = None
    evidence: dict[str, int | float | str] = Field(default_factory=dict)
    status: ObjectionStatus = ObjectionStatus.open

    @model_validator(mode="after")
    def _hard_only_from_code(self):
        if self.severity == Severity.hard and self.source not in (AgentName.checker, AgentName.budget):
            raise ValueError("only code may raise a hard objection")
        return self


class Decision(StrEnum):
    accept = "accept"
    reject = "reject"


class ObjectionResponse(Model):
    objection_id: str
    decision: Decision
    reason: Annotated[str, Field(max_length=200)] = ""


class FlightCounter(Model):
    proposal: FlightProposal
    responses: list[ObjectionResponse]


class StayCounter(Model):
    proposal: StayProposal
    responses: list[ObjectionResponse]


class ActivityCounter(Model):
    proposal: ActivityProposal
    responses: list[ObjectionResponse]


# --- evaluation and results (5.5) ---


class CostBreakdown(Model):
    flights_cents: Cents
    stay_cents: Cents
    activities_cents: Cents
    daily_spend_cents: Cents
    total_cents: Cents
    budget_cents: Cents
    remaining_cents: int


class Violation(Model):
    constraint_id: str
    target_agent: Specialist
    target_option_id: str | None = None
    message: str
    evidence: dict[str, int | float | str] = Field(default_factory=dict)


class Unverified(Model):
    constraint_id: str
    target_option_id: str
    field: str
    message: str


class DroppedItem(Model):
    activity_id: str
    date: dt.date
    reason: str


class ScoreBreakdown(Model):
    subscores: dict[Criterion, float]
    weights: dict[Criterion, float]
    criteria_score: float
    preference_score: float
    total: float
    soft_met: list[str]
    soft_missed: list[str]


class Candidate(Model):
    id: str
    outbound: FlightOption
    inbound: FlightOption
    stay: StayOption
    plan: ActivityPlan
    dropped: list[DroppedItem] = Field(default_factory=list)
    cost: CostBreakdown
    violations: list[Violation] = Field(default_factory=list)
    unverified: list[Unverified] = Field(default_factory=list)
    feasible: bool
    score: ScoreBreakdown | None = None


class CompromiseSource(StrEnum):
    negotiation = "negotiation"
    selection = "selection"
    preference = "preference"
    trimming = "trimming"


class Compromise(Model):
    text: str
    criterion: Criterion | None = None
    delta_cents: int | None = None
    delta_minutes: int | None = None
    source: CompromiseSource


class Itinerary(Model):
    id: str
    letter: Literal["A", "B", "C"]
    label: str
    candidate: Candidate
    compromises: list[Compromise] = Field(default_factory=list)
    not_checked: list[str] = Field(default_factory=list)
    source_note: str = ""


class RelaxOption(Model):
    key: str
    description: str
    patch: dict


class Collision(Model):
    constraint_ids: list[str]
    explanation: str
    relax_options: list[RelaxOption] = Field(default_factory=list)


class UsageTotals(Model):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    est_cost_usd: float = 0.0


class NegotiationResult(Model):
    run_id: str
    outcome: Outcome
    rounds: int
    itineraries: list[Itinerary] = Field(default_factory=list)
    collisions: list[Collision] = Field(default_factory=list)
    message: str = ""
    usage: UsageTotals = Field(default_factory=UsageTotals)
