import pytest
from conftest import load_brief
from helpers import activities, flights, nothing, objects, plan, stays
from pydantic import ValidationError

from trip_planner.agents.base import to_objection
from trip_planner.models import DEFAULT_PRIORITIES, Constraint, IntakeOutput, Objection, TripBriefDraft


def hard(**kw):
    return Constraint(label="x", **kw)


def test_round_trips():
    for model in (load_brief(), flights(), stays(), plan(), activities(), nothing(),
                  objects("flight", "x"), IntakeOutput(brief=TripBriefDraft())):
        assert type(model).model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize("changes", [
    {"return_date": "2027-05-10"}, {"return_date": "2027-07-01"}, {"destination": "BOS"},
])
def test_bad_dates_and_route_rejected(changes):
    with pytest.raises(ValidationError):
        load_brief(**changes)


def test_priorities_completed_and_ids_assigned():
    brief = load_brief(priorities=["pace"], hard=[hard(kind="max_stops", leg="both", number=0)])
    assert brief.priorities == ["pace"] + [c for c in DEFAULT_PRIORITIES if c != "pace"]
    assert brief.hard[0].id == "H1"


@pytest.mark.parametrize("kw", [
    {"kind": "max_stops", "leg": "both"}, {"kind": "earliest_departure", "time": "09:00"},
    {"kind": "stay_type", "tag": "castle"}, {"kind": "accessibility"},
])
def test_constraint_needs_its_params(kw):
    with pytest.raises(ValidationError):
        hard(**kw)


def test_accessibility_cannot_be_soft():
    with pytest.raises(ValidationError):
        load_brief(soft=[hard(kind="accessibility", tag="step_free")])


def test_model_objections_are_soft():
    objection = to_objection(objects("flight", "x").objections[0], "stay", 2, 1)
    assert (objection.id, objection.severity) == ("o2-1", "soft")
    with pytest.raises(ValidationError):
        Objection(id="o", round=1, source="stay", severity="hard", target_agent="flight", message="m")
