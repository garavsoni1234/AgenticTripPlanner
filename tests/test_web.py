"""The local web interface, driven with a scripted model."""

import argparse
import json
import time

import pytest
from conftest import ROOT, TODAY
from fastapi.testclient import TestClient
from helpers import script
from test_cli import intake

from trip_planner import web
from trip_planner.llm import FakeLLM


def make(tmp_path, scripted):
    args = argparse.Namespace(
        config=None, db=str(tmp_path / "web.db"), data_dir=str(ROOT / "data" / "mock"), title=None, verbose=0)
    site = web.Web(args, FakeLLM(scripted), TODAY)
    return site, TestClient(site.create_app(), base_url="http://127.0.0.1:8000")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


def wait_for_job(site, trip_id):
    for _ in range(100):
        if site.jobs[trip_id].status != "running":
            return site.jobs[trip_id]
        time.sleep(0.05)
    raise AssertionError("the plan did not finish")


def test_page_and_local_only_guards(tmp_path):
    _, client = make(tmp_path, {})
    assert "Trip planner" in client.get("/").text
    assert client.get("/api/trips").json() == []
    assert client.get("/api/trips", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/drafts", json={"request": "x"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/trips", headers={"host": "localhost:8000"}).status_code == 200


def test_plan_a_trip_from_describe_to_export(tmp_path):
    site, client = make(tmp_path, {**script(), ("intake", "parse"): [intake(budget_cents=None), intake()]})

    d = client.post("/api/drafts", json={"request": "Lisbon in May"}).json()
    assert d["status"] == "questions" and "budget" in d["questions"][0]["question"].lower()
    assert client.post(f"/api/drafts/{d['draft_id']}/answers", json={"answers": [""]}).status_code == 400

    d = client.post(f"/api/drafts/{d['draft_id']}/answers", json={"answers": ["$6000"]}).json()
    assert d["status"] == "ready" and {"label": "Route", "value": "Boston to Lisbon"} in d["brief"]

    trip_id = client.post(f"/api/drafts/{d['draft_id']}/plan").json()["trip_id"]
    job = wait_for_job(site, trip_id)
    assert job.status == "done", job.error

    events = [json.loads(line[6:]) for line in client.get(f"/api/trips/{trip_id}/stream").text.splitlines()
              if line.startswith("data: ")]
    assert events[-1] == {"type": "done", "status": "done", "error": None}
    texts = [e["text"] for e in events if e["type"] == "event" and not e["minor"]]
    assert any("TAP" in t for t in texts) and not any("FL-" in t for t in texts)

    result = client.get(f"/api/trips/{trip_id}/result").json()
    assert result["trip"]["title"] == "Lisbon May 2027" and not result["running"]
    first = result["options"][0]
    assert first["letter"] == "A" and first["total"].startswith("$") and first["flights"] and first["stay"]

    assert client.post(f"/api/trips/{trip_id}/choose", json={"letter": "B"}).json() == {"chosen": "B"}
    assert client.get(f"/api/trips/{trip_id}/result").json()["options"][1]["chosen"]
    export = client.get(f"/api/trips/{trip_id}/export?option=A")
    assert export.status_code == 200 and export.text.startswith("# Lisbon May 2027")
    assert "attachment" in export.headers["content-disposition"]

    assert client.get("/api/trips").json()[0]["id"] == trip_id
    assert client.delete(f"/api/trips/{trip_id}").status_code == 200 and client.get("/api/trips").json() == []


def test_errors_are_shown_not_raised(tmp_path):
    _, client = make(tmp_path, {})
    assert client.post("/api/drafts", json={"request": "  "}).status_code == 400
    assert client.post("/api/drafts/nope/plan").status_code == 404
    assert client.get("/api/trips/nope/result").status_code == 400


def test_only_one_plan_at_a_time(tmp_path):
    site, client = make(tmp_path, {("intake", "parse"): [intake()]})
    d = client.post("/api/drafts", json={"request": "Lisbon"}).json()
    site.jobs["other"] = web.Job("other", set())
    response = client.post(f"/api/drafts/{d['draft_id']}/plan")
    assert response.status_code == 409 and "still running" in response.json()["error"]


def test_failed_plan_reports_the_error(tmp_path):
    site, client = make(tmp_path, {("intake", "parse"): [intake()]})
    d = client.post("/api/drafts", json={"request": "Lisbon"}).json()
    trip_id = client.post(f"/api/drafts/{d['draft_id']}/plan").json()["trip_id"]
    job = wait_for_job(site, trip_id)  # no flight script: the fake model fails
    assert job.status == "error"
    assert client.get(f"/api/trips/{trip_id}/result").json()["error"]
    assert json.loads(client.get(f"/api/trips/{trip_id}/stream").text.strip().splitlines()[-1][6:])["status"] == "error"


def test_info_lists_the_cities(tmp_path):
    _, client = make(tmp_path, {})
    info = client.get("/api/info").json()
    assert info["live"] is False and info["cities"] == ["Boston", "Lisbon", "New York", "Rome"]
