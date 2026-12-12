"""Intake agent: free text to a trip brief."""

from __future__ import annotations

import datetime as dt

from pydantic import ValidationError

from ..models import (
    ConstraintKind,
    Criterion,
    IntakeOutput,
    IntakeQuestion,
    InterestTag,
    Pace,
    QuestionField,
    StayFeature,
    StayType,
    TripBrief,
    TripBriefDraft,
)
from ..tools.specs import intake_tools
from .base import AgentContext, call_agent

VOCABULARIES = {
    "interests": [v.value for v in InterestTag],
    "pace": [v.value for v in Pace],
    "priorities": [v.value for v in Criterion],
    "constraint_kinds": [v.value for v in ConstraintKind],
    "stay_features": [v.value for v in StayFeature],
    "stay_types": [v.value for v in StayType],
    "accessibility_tags": ["step_free"],
}

TEMPLATE_QUESTIONS = {
    "origin": "Which city are you leaving from?",
    "destination": "Which city do you want to visit?",
    "dates": "What are your exact departure and return dates (YYYY-MM-DD)?",
    "travellers": "How many adults and children are travelling?",
    "budget": "What is your total budget in US dollars?",
}


def _validator(ctx: AgentContext):
    def validate(output: IntakeOutput) -> list[str]:
        d, errors = output.brief, []
        for name in ("origin", "destination"):
            code = getattr(d, name)
            if code is not None and code not in ctx.data.places:
                errors.append(f"{name}: unknown city code {code!r}; use lookup_place")
        if d.origin and d.origin == d.destination:
            errors.append("destination must differ from origin")
        if d.depart_date and d.return_date:
            if not 0 < (d.return_date - d.depart_date).days <= 30:
                errors.append("return_date must be 1 to 30 days after depart_date")
        if d.budget_cents is not None and d.budget_cents <= 0:
            errors.append("budget_cents must be positive")
        tags = {v.value for v in InterestTag} | set(ctx.data.activities)
        for c in d.hard + d.soft:
            if c.kind == ConstraintKind.must_include_activity and c.tag not in tags:
                errors.append(f"unknown activity tag {c.tag!r}")
        if any(c.kind in (ConstraintKind.accessibility, ConstraintKind.must_include_activity) for c in d.soft):
            errors.append("accessibility and must_include_activity may only be hard")
        return errors

    return validate


def parse(
    ctx: AgentContext, *, today: dt.date, request: str, transcript: list[dict],
    draft: TripBriefDraft | None, preferences: dict,
) -> IntakeOutput:
    return call_agent(
        ctx, "intake", "parse", IntakeOutput, intake_tools(ctx.data), _validator(ctx),
        today=today, request=request, transcript=transcript, partial_brief=draft,
        preferences=preferences, vocabularies=VOCABULARIES,
    ).output


def revise(ctx: AgentContext, *, today: dt.date, change: str, brief: TripBrief, preferences: dict) -> IntakeOutput:
    return call_agent(
        ctx, "intake", "revise", IntakeOutput, intake_tools(ctx.data), _validator(ctx),
        today=today, request=change, current_brief=brief,
        preferences=preferences, vocabularies=VOCABULARIES,
    ).output


_PREF_FIELDS = {
    "default_origin": "origin",
    "default_travellers": "travellers",
    "default_budget_cents": "budget_cents",
    "default_priorities": "priorities",
    "default_pace": "pace",
    "default_interests": "interests",
    "default_hard": "hard",
    "default_soft": "soft",
}


def complete(
    draft: TripBriefDraft, preferences: dict, include_daily_spend: bool, raw_request: str
) -> tuple[TripBrief | None, list[str]]:
    """Fill gaps from preferences. Returns the brief, or the names of missing fields."""
    values = draft.model_dump()
    for key, name in _PREF_FIELDS.items():
        if key in preferences and values.get(name) in (None, []):
            values[name] = preferences[key]
    missing = [name for name in ("origin", "destination") if not values["origin" if name == "origin" else name]]
    if not values["depart_date"] or not values["return_date"]:
        missing.append("dates")
    if not values["travellers"]:
        missing.append("travellers")
    if not values["budget_cents"]:
        missing.append("budget")
    if missing:
        return None, missing
    if values["include_daily_spend"] is None:
        values["include_daily_spend"] = include_daily_spend
    if values["pace"] is None:
        values["pace"] = Pace.moderate
    try:
        return TripBrief.model_validate({**values, "raw_request": raw_request}), []
    except ValidationError:
        return None, ["dates"]


MAX_CITY_CHOICES = 12


def questions_for(
    missing: list[str], asked: list[IntakeQuestion], cities: list[str] | None = None
) -> list[IntakeQuestion]:
    """The model's questions, with a templated one for any missing field it did not ask about.

    With `cities`, a question about the origin or destination also lists the cities the planner knows,
    so "no matching city" tells the user what to pick instead."""
    covered = {str(q.field) for q in asked}
    extra = [
        IntakeQuestion(field=QuestionField(m), question=TEMPLATE_QUESTIONS[m])
        for m in missing if m not in covered
    ]
    questions = [q for q in asked if str(q.field) in missing] + extra
    if cities:
        names = sorted(cities)
        for i, q in enumerate(questions):
            if str(q.field) not in ("origin", "destination"):
                continue
            if len(names) <= MAX_CITY_CHOICES:
                questions[i] = q.model_copy(update={
                    "choices": names, "question": f"{q.question} Available cities: {', '.join(names)}."})
            else:
                questions[i] = q.model_copy(update={
                    "question": f"{q.question} The planner knows {len(names)} cities, "
                                f"for example {', '.join(names[:8])}."})
    return questions
