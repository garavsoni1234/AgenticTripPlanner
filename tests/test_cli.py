import io
import json

import pytest
from conftest import ROOT, TODAY
from helpers import activities, flights, script, stays

from trip_planner import cli, db
from trip_planner.llm import FakeLLM
from trip_planner.models import Constraint, IntakeOutput, IntakeQuestion, TripBriefDraft

FIELDS = dict(origin="BOS", destination="LIS", depart_date="2027-05-10", return_date="2027-05-15",
              travellers={"adults": 2}, budget_cents=600000, interests=["food"])


def intake(**changes):
    return IntakeOutput(brief=TripBriefDraft.model_validate({**FIELDS, **changes}))


@pytest.fixture
def app(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))

    def go(*argv, script=None, stdin=""):
        out = io.StringIO()
        llm = FakeLLM(script or {})
        code = cli.main(["--db", str(tmp_path / "t.db"), "--data-dir", str(ROOT / "data" / "mock"), *argv],
                        llm=llm, today=TODAY, stdin=io.StringIO(stdin), stdout=out)
        go.llm = llm
        go.err = capsys.readouterr().err
        return code, out.getvalue()

    go.path = tmp_path / "t.db"
    return go


def trips(app):
    conn = db.connect(app.path)
    return db.TripRepo(conn).list()


def test_help_data_and_prefs(app):
    assert app("--help")[0] == 0
    assert app("data", "check")[0] == 0
    assert app("prefs", "set", "default_pace", "fast")[0] == 1
    assert app("prefs", "set", "default_origin", "BOS")[0] == 0
    assert 'default_origin = "BOS"' in app("prefs", "show")[1]
    assert app("prefs", "unset", "default_origin")[0] == 0


def test_brief_show_delete(app):
    code, out = app("brief", "Lisbon please", script={("intake", "parse"): [intake()]})
    trip = trips(app)[0]
    assert code == 0 and trip.status == "draft" and trip.title == "Lisbon May 2027" and "billed" in out
    assert "Boston to Lisbon" in app("trips", "show", trip.id)[1]
    assert trip.id in app("trips", "list")[1]
    assert app("trips", "delete", trip.id, "--yes")[0] == 0 and trips(app) == []


def test_missing_budget_is_asked(app):
    s = {("intake", "parse"): [intake(budget_cents=None), intake()]}
    code, out = app("brief", "Lisbon", script=s, stdin="$6000\n")
    assert code == 0 and "total budget" in out


def test_no_input_with_missing_fields_fails(app):
    assert app("brief", "Lisbon", "--no-input", script={("intake", "parse"): [intake(budget_cents=None)]})[0] == 1


def test_saved_origin_means_no_question(app):
    app("prefs", "set", "default_origin", "BOS")
    code, out = app("brief", "Lisbon", "--no-input", script={("intake", "parse"): [intake(origin=None)]})
    assert code == 0 and trips(app)[0].brief.origin == "BOS"


def test_unknown_city_is_repaired(app):
    code, _ = app("brief", "x", script={("intake", "parse"): [intake(origin="XXX"), intake()]})
    assert code == 0 and len(app.llm.calls) == 1
    assert IntakeQuestion(field="budget", question="?").choices == []


def saved_trip(app):
    app("brief", "Lisbon", script={("intake", "parse"): [intake()]})
    return trips(app)[0].id


@pytest.mark.parametrize("agent,proposal", [("flight", flights()), ("stay", stays()), ("activity", activities())])
def test_debug_propose(app, agent, proposal):
    trip_id = saved_trip(app)
    code, out = app("debug", "propose", trip_id, "--agent", agent, script={(agent, "propose"): [proposal]})
    assert code == 0 and json.loads(out)["options"]


def test_negotiate_history_choose_export(app, tmp_path):
    trip_id = saved_trip(app)
    code, out = app("negotiate", trip_id, script=script())
    assert code == 0 and "Option A (balanced)" in out
    runs = app("history", trip_id)[1]
    assert "settled" in runs
    assert "r1 propose flight: proposed" in app("history", trip_id, "--run", runs.split()[0])[1]
    assert app("export", trip_id)[1].startswith("# Lisbon May 2027")
    assert app("choose", trip_id, "B")[0] == 0 and trips(app)[0].status == "approved"
    target = tmp_path / "trip.md"
    assert app("export", trip_id, "-o", str(target))[0] == 0 and "## Option B" in target.read_text()
    code, out = app("negotiate", trip_id, "--json", script=script())
    assert code == 0 and json.loads(out)["outcome"] == "settled"


def no_plan_script():
    from helpers import respond
    return script(critiques=2, flight_counter=[respond("flight", flights(), "reject")],
                  stay_counter=[respond("stay", stays(), "reject")],
                  activity_counter=[respond("activity", activities(), "reject")])


def test_negotiate_exit_4_when_nothing_fits(app):
    app("brief", "Lisbon", script={("intake", "parse"): [intake(budget_cents=90000)]})
    code, out = app("negotiate", trips(app)[0].id, script=no_plan_script())
    assert code == 4 and "Raise budget" in out


def test_interactive_plan_choose_b(app):
    s = {("intake", "parse"): [intake()], **script()}
    code, out = app("plan", "Lisbon", script=s, stdin="y\nd A\nB\n")
    trip = trips(app)[0]
    assert code == 0 and trip.status == "approved" and "### Day by day" in out
    assert trip.chosen_itinerary_id


def test_interactive_change_makes_a_second_run(app):
    first, second = script(), script()
    s = {k: first[k] + second[k] for k in first}
    s[("intake", "parse")] = [intake()]
    s[("intake", "revise")] = [intake(budget_cents=700000)]
    code, out = app("plan", "Lisbon", script=s, stdin="y\nc more budget\ny\nq\n")
    assert code == 0 and "$6,000" in out and "$7,000" in out
    conn = db.connect(app.path)
    assert len(db.RunRepo(conn).list_for_trip(trips(app)[0].id)) == 2


def test_raise_budget_after_no_plan(app):
    first, second = no_plan_script(), script()
    s = {k: first.get(k, []) + second.get(k, []) for k in {**first, **second}}
    s[("intake", "parse")] = [intake(budget_cents=90000)]
    code, out = app("plan", "Lisbon", script=s, stdin="y\n1\nq\n")
    assert code == 0 and "Option A (balanced)" in out and trips(app)[0].brief.budget_cents > 90000


def test_removing_accessibility_needs_confirmation(app):
    access = Constraint(kind="accessibility", tag="step_free", label="Step-free")
    app("brief", "Lisbon", script={("intake", "parse"): [intake(hard=[access])]})
    trip_id = trips(app)[0].id
    code, out = app("revise", trip_id, "no need", script={("intake", "revise"): [intake()]}, stdin="n\n")
    assert code == 0 and "removes an accessibility" in out and "Nothing changed" in out
    assert trips(app)[0].brief.hard
