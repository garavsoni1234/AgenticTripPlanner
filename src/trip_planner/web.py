"""Local web interface (SPEC section 10.2).

A thin layer over the same code the command line uses. It listens on this computer
only: it binds 127.0.0.1, refuses other Host headers and refuses requests that
come from another website's page. That keeps the Claude Code backend inside its
personal-use terms.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from . import cli, coordinator, db, live, render
from .agents import intake
from .config import ConfigError
from .data import DataError
from .llm import AgentOutputError, AgentRefusalError, LLMAuthError, LLMError
from .models import IntakeOutput, TripBrief
from .plain import plain

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
WHO = {
    "flight": "Flight agent", "stay": "Stay agent", "activity": "Activity agent", "budget": "Budget check",
    "checker": "Rules check", "coordinator": "Coordinator", "intake": "Intake agent",
}


class Busy(Exception):
    pass


class NotFound(Exception):
    pass


class Lines:
    """A file-like object that keeps what the app prints, one line at a time."""

    def __init__(self, sink: list[str]):
        self.sink, self.partial = sink, ""

    def write(self, text: str) -> int:
        *done, self.partial = (self.partial + text).split("\n")
        self.sink.extend(line for line in done if line)
        return len(text)

    def flush(self) -> None:
        pass


@dataclass
class Draft:
    id: str
    request: str
    transcript: list[dict] = field(default_factory=list)
    output: IntakeOutput | None = None
    brief: TripBrief | None = None
    questions: list = field(default_factory=list)
    rounds: int = 0
    trip_id: str | None = None
    diff: str = ""


@dataclass
class Job:
    trip_id: str
    prior_runs: set[str]
    status: str = "running"
    error: str | None = None
    result: object = None
    log: list[str] = field(default_factory=list)


class Payload(BaseModel):
    request: str = ""
    answers: list[str] = []
    change: str = ""
    confirm: bool = False
    letter: str = ""


def event_view(event: dict, data) -> dict:
    p, kind, agent = event["payload"], event["kind"], event["agent"]
    who = WHO.get(agent, agent.title())
    minor = False
    if kind == "llm_call":
        text, minor = f"{who} finished its {p['call']} step", True
    elif kind == "proposal" and "plans" in p:
        text = f"{who} proposed {len(p['plans'])} day-by-day plan{'s' if len(p['plans']) != 1 else ''}"
    elif kind == "proposal":
        text = f"{who} {render.history_line(event, data).partition(': ')[2]}"
    elif kind == "objection":
        text = f"{who} to {WHO.get(p['target_agent'], p['target_agent'])}: {plain(p['message'], data)}"
    elif kind == "response":
        if p["decision"] == "accept":
            text = f"{who} accepted the change"
            if p.get("new_rank1"):
                text += f" and now prefers {plain(p['new_rank1'].partition('@')[0], data)}"
        else:
            text = f"{who} held its position: {plain(p.get('reason', ''), data)}"
    elif kind == "violation_summary":
        text = f"Checked {p['candidates']} combinations against your requirements: {p['feasible']} are possible"
    elif kind == "decision" and "candidates" in p:
        text = f"Put together {p['candidates']} possible plans"
    elif kind == "decision" and "outcome" in p:
        text = f"Finished: {str(p['outcome']).replace('_', ' ')}"
    elif kind == "decision":
        n, new = p.get("feasible_options", 0), p.get("new_objections", 0)
        text = (f"{n} workable option{'s' if n != 1 else ''}; "
                + (f"{new} new objection{'s' if new != 1 else ''} to answer" if new else "no new objections"))
    elif kind == "error":
        text = f"Problem: {p.get('error', '')}"
    else:
        text = render.history_line(event, data).partition(": ")[2]
    return {"seq": event["seq"], "round": event["round"], "phase": event["phase"], "agent": agent,
            "kind": kind, "text": text, "minor": minor}


def option_view(it, data, chosen_id: str | None) -> dict:
    c = it.candidate
    return {
        "id": it.id, "letter": it.letter, "label": it.label, "chosen": it.id == chosen_id,
        "total": render.money(c.cost.total_cents),
        "headline": f"{render.flight_phrase(it)}, {render.type_words(c.stay)} in {c.stay.neighbourhood}",
        "cost": [{"item": a, "amount": b} for a, b in render.cost_rows(c.cost)],
        "flights": [render.flight_line("Outbound", c.outbound), render.flight_line("Return", c.inbound)],
        "stay": render.stay_line(c.stay),
        "days": [{"title": t, "items": items} for t, items in render.day_items(it, data)],
        "compromises": [x.text for x in it.compromises],
        "not_checked": it.not_checked,
        "note": it.source_note,
    }


class Web:
    def __init__(self, args: argparse.Namespace, llm=None, today=None):
        self.args, self.llm, self.today = args, llm, today
        self.drafts: dict[str, Draft] = {}
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    # --- plumbing ---

    @contextlib.contextmanager
    def open(self, stdout=None) -> Iterator[cli.App]:
        app = cli.App(self.args, self.llm, self.today, None, stdout or Lines([]))
        try:
            if self.llm is None:
                self.llm = app.llm  # keep one client, so the sign-in is checked once
            yield app
        finally:
            app.close()

    def draft(self, draft_id: str) -> Draft:
        if draft_id not in self.drafts:
            raise NotFound("That draft has expired; describe the trip again.")
        return self.drafts[draft_id]

    def draft_view(self, app: cli.App, d: Draft, status: str | None = None) -> dict:
        view = {"draft_id": d.id, "status": status or ("ready" if d.brief else "questions"), "diff": d.diff,
                "trip_id": d.trip_id}
        if d.brief:
            view["brief"] = [{"label": k, "value": v} for k, v in render.brief_fields(d.brief, app.data).items()]
        else:
            view["questions"] = [{"question": q.question, "choices": q.choices} for q in d.questions]
        return view

    def advance(self, app: cli.App, d: Draft) -> dict:
        prefs = app.preferences()
        brief, missing = intake.complete(d.output.brief, prefs, app.config.costs.include_daily_spend, d.request)
        if brief:
            d.brief, d.questions = brief, []
            return self.draft_view(app, d)
        if d.rounds >= app.config.limits.max_intake_rounds:
            raise cli.CliError("Still missing: " + ", ".join(missing))
        d.questions = intake.questions_for(missing, d.output.questions, app.city_names())
        return self.draft_view(app, d)

    def parse(self, app: cli.App, d: Draft, first: bool) -> dict:
        d.output = intake.parse(
            app.agent_context(), today=app.today, request=d.request, transcript=d.transcript,
            draft=None if first else d.output.brief, preferences=app.preferences())
        return self.advance(app, d)

    # --- planning jobs ---

    def start_job(self, trip_id: str, brief: TripBrief) -> Job:
        with self.lock:
            if any(j.status == "running" for j in self.jobs.values()):
                raise Busy("Another plan is still running. Wait for it to finish.")
            with self.open() as app:
                prior = {r["id"] for r in db.RunRepo(app.conn).list_for_trip(trip_id)}
            job = self.jobs[trip_id] = Job(trip_id, prior)
        threading.Thread(target=self.run_job, args=(job, brief), daemon=True).start()
        return job

    def run_job(self, job: Job, brief: TripBrief) -> None:
        try:
            with self.open(Lines(job.log)) as app:
                job.result = app.run_negotiation(job.trip_id, brief)
            job.status = "done"
        except Exception as e:  # shown in the page; the run is recorded as an error
            job.error, job.status = str(e) or e.__class__.__name__, "error"

    def stream(self, trip_id: str, last_seq: int) -> Iterator[str]:
        """Server-sent events: the run's saved events as they are written, then one `done`."""
        job, logged = self.jobs.get(trip_id), 0

        def send(item: dict, seq: int | None = None) -> str:
            return (f"id: {seq}\n" if seq else "") + f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

        with self.open() as app:
            runs = db.RunRepo(app.conn)
            while True:
                running = bool(job and job.status == "running")  # read first, so the last events are not missed
                if job:
                    for line in job.log[logged:]:
                        yield send({"type": "log", "text": line})
                    logged = len(job.log)
                found = [r for r in runs.list_for_trip(trip_id) if not job or r["id"] not in job.prior_runs]
                if found:
                    for event in runs.events(found[-1]["id"]):
                        if event["seq"] > last_seq:
                            last_seq = event["seq"]
                            yield send({"type": "event", **event_view(event, app.data)}, event["seq"])
                if not running:
                    yield send({"type": "done", "status": job.status if job else "done",
                                "error": job.error if job else None})
                    return
                time.sleep(0.4)

    # --- the app ---

    def create_app(self) -> FastAPI:
        app = FastAPI(title="Trip planner", docs_url=None, redoc_url=None, openapi_url=None)
        web = self

        @app.middleware("http")
        async def local_only(request: Request, call_next):
            origin = request.headers.get("origin")
            if urlsplit("//" + request.headers.get("host", "")).hostname not in LOCAL_HOSTS or (
                    origin and urlsplit(origin).hostname not in LOCAL_HOSTS):
                return JSONResponse({"error": "This page only works from this computer."}, status_code=403)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        def fail(status: int):
            return lambda request, exc: JSONResponse({"error": str(exc)}, status_code=status)

        for kinds, status in (
            ((cli.CliError, ConfigError, DataError, db.PreferenceError), 400),
            ((NotFound,), 404), ((Busy,), 409),
            ((AgentRefusalError, AgentOutputError), 422),
            ((LLMAuthError, LLMError, live.LiveDataError), 502),
        ):
            for kind in kinds:
                app.add_exception_handler(kind, fail(status))

        @app.get("/")
        def page():
            return FileResponse(STATIC / "index.html")

        @app.get("/api/info")
        def info():
            with web.open() as a:
                names = sorted(p.city for p in a.data.places.values())
            return {"live": a.live, "cities": names}

        @app.get("/api/trips")
        def trips():
            with web.open() as a:
                found = db.TripRepo(a.conn).list()
                return [{"id": t.id, "title": t.title, "status": t.status, "created_at": t.created_at}
                        for t in reversed(found)]

        @app.delete("/api/trips/{trip_id}")
        def delete_trip(trip_id: str):
            with web.open() as a:
                a.trip(trip_id)
                db.TripRepo(a.conn).delete(trip_id)
            return {"deleted": trip_id}

        @app.post("/api/drafts")
        def new_draft(body: Payload):
            if not body.request.strip():
                raise cli.CliError("Describe the trip you want.")
            d = Draft(uuid.uuid4().hex[:12], body.request.strip())
            with web.open() as a:
                view = web.parse(a, d, first=True)
            web.drafts[d.id] = d
            return view

        @app.post("/api/drafts/{draft_id}/answers")
        def answers(draft_id: str, body: Payload):
            d = web.draft(draft_id)
            if len(body.answers) != len(d.questions) or not all(x.strip() for x in body.answers):
                raise cli.CliError("Please answer every question.")
            d.transcript += [{"question": q.question, "answer": x.strip()} for q, x in zip(d.questions, body.answers)]
            d.rounds += 1
            with web.open() as a:
                return web.parse(a, d, first=False)

        @app.post("/api/drafts/{draft_id}/change")
        def change(draft_id: str, body: Payload):
            d = web.draft(draft_id)
            if not d.brief or not body.change.strip():
                raise cli.CliError("Describe what should change.")
            with web.open() as a:
                new = a.revised(d.brief, body.change.strip())
                if a.removes_accessibility(d.brief, new) and not body.confirm:
                    view = web.draft_view(a, d)
                    view.update(status="confirm_accessibility", diff=render.brief_diff(d.brief, new, a.data))
                    return view
                d.diff, d.brief = render.brief_diff(d.brief, new, a.data), new
                return web.draft_view(a, d)

        @app.post("/api/drafts/{draft_id}/plan")
        def plan(draft_id: str):
            d = web.draft(draft_id)
            if not d.brief:
                raise cli.CliError("The brief is not complete yet.")
            with web.open() as a:
                if d.trip_id:
                    db.TripRepo(a.conn).update_brief(d.trip_id, d.brief)
                else:
                    d.trip_id = a.save_trip(d.brief)
            web.start_job(d.trip_id, d.brief)
            return {"trip_id": d.trip_id}

        @app.post("/api/trips/{trip_id}/edit")
        def edit(trip_id: str):
            with web.open() as a:
                trip = a.trip(trip_id)
                d = Draft(uuid.uuid4().hex[:12], trip.brief.raw_request, brief=trip.brief, trip_id=trip.id)
                web.drafts[d.id] = d
                return web.draft_view(a, d)

        @app.get("/api/trips/{trip_id}/result")
        def result(trip_id: str):
            with web.open() as a:
                trip = a.trip(trip_id)
                job = web.jobs.get(trip_id)
                runs = db.RunRepo(a.conn).list_for_trip(trip_id)
                run = runs[-1] if runs else None
                options, relax, message = [], [], ""
                if run and not (job and job.status == "running"):
                    found = db.ItineraryRepo(a.conn).list_for_run(run["id"])
                    options = [option_view(i, a.data, trip.chosen_itinerary_id) for i in found]
                    if job and job.result and job.result.run_id == run["id"]:
                        message = plain(job.result.message, a.data)
                        if not found:
                            message = render.collision_block(job.result).partition("\nWays to relax:")[0]
                            relax = [{"index": n, "description": o.description}
                                     for n, o in enumerate(render.relax_options(job.result), 1)]
                return {
                    "trip": {"id": trip.id, "title": trip.title, "status": trip.status},
                    "brief": [{"label": k, "value": v} for k, v in render.brief_fields(trip.brief, a.data).items()],
                    "running": bool(job and job.status == "running"),
                    "error": job.error if job and job.status == "error" else None,
                    "run": {"outcome": run["outcome"], "rounds": run["rounds"], "calls": run["llm_calls"]}
                    if run else None,
                    "message": message, "options": options, "relax": relax,
                }

        @app.post("/api/trips/{trip_id}/relax/{index}")
        def relax(trip_id: str, index: int):
            job = web.jobs.get(trip_id)
            options = render.relax_options(job.result) if job and job.result else []
            if not 1 <= index <= len(options):
                raise cli.CliError("That option is no longer available.")
            with web.open() as a:
                brief = coordinator.apply_patch(a.trip(trip_id).brief, options[index - 1].patch)
                db.TripRepo(a.conn).update_brief(trip_id, brief)
            web.start_job(trip_id, brief)
            return {"trip_id": trip_id}

        @app.post("/api/trips/{trip_id}/choose")
        def choose(trip_id: str, body: Payload):
            with web.open() as a:
                trip = a.trip(trip_id)
                chosen = a.find_itinerary(trip, body.letter)
                db.TripRepo(a.conn).choose(trip_id, chosen.id)
            return {"chosen": chosen.letter}

        @app.get("/api/trips/{trip_id}/export")
        def export(trip_id: str, option: str | None = None):
            with web.open() as a:
                trip = a.trip(trip_id)
                text = a.export_text(trip, option)
            name = "".join(ch if ch.isalnum() else "-" for ch in trip.title.lower()).strip("-") or "trip"
            return PlainTextResponse(
                text, media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{name}.md"'})

        @app.get("/api/trips/{trip_id}/stream")
        def stream(trip_id: str, request: Request):
            with web.open() as a:
                a.trip(trip_id)
            last = int(request.headers.get("last-event-id") or 0)
            return StreamingResponse(
                web.stream(trip_id, last), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

        return app


def serve(args: argparse.Namespace, port: int, llm=None, today=None) -> None:
    """Run the web interface. The address is fixed to this computer on purpose."""
    uvicorn.run(Web(args, llm, today).create_app(), host="127.0.0.1", port=port, log_level="warning")
