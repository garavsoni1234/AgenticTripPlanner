"""Command-line interface (SPEC section 13)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path

from . import claude_code, coordinator, db, live, render
from .agents import activity as activity_agent
from .agents import base, intake
from .agents import flight as flight_agent
from .agents import stay as stay_agent
from .config import ConfigError, load_config
from .data import DataError, load_data
from .llm import (
    AgentOutputError,
    AgentRefusalError,
    AnthropicLLM,
    CostLimitReached,
    LLMAuthError,
    LLMError,
    RunBudget,
)
from .models import ConstraintKind, TripBrief
from .tools import mock

EXIT_OK, EXIT_ERROR, EXIT_API, EXIT_NO_PLAN, EXIT_COST, EXIT_INTERRUPTED = 0, 1, 3, 4, 5, 130
BILLING_NOTE = "Planning calls the Claude API, which is billed per token."
PLAN_NOTE = "Planning runs through your Claude Code sign-in and counts against your plan's usage limits."


class CliError(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trip-planner", description="Multi-agent trip planner")
    parser.add_argument("--config", help="TOML config file")
    parser.add_argument("--db", help="SQLite database file")
    parser.add_argument("--data-dir", help="mock data folder")
    parser.add_argument("-v", "--verbose", action="count", default=0)
    sub = parser.add_subparsers(dest="command", required=True)

    data = sub.add_parser("data", help="check the mock data").add_subparsers(dest="action", required=True)
    data.add_parser("check")

    prefs = sub.add_parser("prefs", help="saved preferences").add_subparsers(dest="action", required=True)
    prefs.add_parser("show")
    p = prefs.add_parser("set")
    p.add_argument("key")
    p.add_argument("value")
    prefs.add_parser("unset").add_argument("key")

    p = sub.add_parser("brief", help="describe a trip and save it")
    p.add_argument("request", nargs="?")
    p.add_argument("--title")
    p.add_argument("--no-input", action="store_true")

    trips = sub.add_parser("trips", help="saved trips").add_subparsers(dest="action", required=True)
    trips.add_parser("list")
    trips.add_parser("show").add_argument("id")
    p = trips.add_parser("delete")
    p.add_argument("id")
    p.add_argument("--yes", action="store_true")

    debug = sub.add_parser("debug", help="developer tools").add_subparsers(dest="action", required=True)
    p = debug.add_parser("propose")
    p.add_argument("id")
    p.add_argument("--agent", required=True, choices=["flight", "stay", "activity"])

    p = sub.add_parser("negotiate", help="plan options for a saved trip")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("history", help="show negotiation runs")
    p.add_argument("id")
    p.add_argument("--run")

    p = sub.add_parser("plan", help="plan a trip interactively")
    p.add_argument("request", nargs="?")
    p.add_argument("--title")
    p.add_argument("--no-input", action="store_true")
    p = sub.add_parser("revise", help="change a saved trip and plan again")
    p.add_argument("id")
    p.add_argument("change")
    p = sub.add_parser("choose", help="approve an option")
    p.add_argument("id")
    p.add_argument("itinerary", help="letter or itinerary ID")
    p = sub.add_parser("serve", help="open the web interface on this computer")
    p.add_argument("--port", type=int, default=8000)
    p = sub.add_parser("export", help="export an itinerary as Markdown")
    p.add_argument("id")
    p.add_argument("--itinerary", help="letter or itinerary ID")
    p.add_argument("-o", "--output")
    return parser


class App:
    def __init__(self, args, llm, today, stdin, stdout):
        self.args = args
        self.stdin, self.stdout = stdin, stdout
        self.today = today or dt.date.today()
        self.config = load_config(args.config)
        if args.db:
            self.config.storage.db_path = args.db
        if args.data_dir:
            self.config.data.mock_dir = args.data_dir
        self.sample = load_data(self.config.data.mock_dir)
        source = self.config.data.source
        self.api_key = os.environ.get(live.KEY_ENV)
        self.live = source == "live" or (source == "auto" and bool(self.api_key))
        if self.live:
            if not self.api_key:
                raise ConfigError(f"live data needs the {live.KEY_ENV} environment variable")
            world = Path(self.config.data.mock_dir).parent / "world_places.json"
            self.sample = live.with_world_places(self.sample, world)
        self.data = self.sample
        self._llm = self.llm_override = llm
        self.claude_binary = None
        if llm is None and self.config.api.backend != "api":
            self.claude_binary = claude_code.find_binary()
            if not self.claude_binary and self.config.api.backend == "claude_code":
                raise ConfigError("Claude Code was not found; set CLAUDE_BIN to its path")
        self._conn = None
        self._noted = False

    # --- helpers ---

    @property
    def llm(self):
        if self._llm is None:
            if self.claude_binary:
                self._llm = claude_code.ClaudeCodeLLM(self.config, self.claude_binary)
            else:
                self._llm = AnthropicLLM(self.config)
        return self._llm

    @property
    def conn(self):
        if self._conn is None:
            self._conn = db.connect(self.config.storage.db_path)
        return self._conn

    def close(self):
        if self._conn is not None:
            self._conn.close()

    def out(self, text: str = ""):
        print(text, file=self.stdout, flush=True)

    def ask(self, prompt: str) -> str | None:
        """One line from the user, or None at end of input."""
        print(prompt, end=" ", file=self.stdout, flush=True)
        line = self.stdin.readline()
        return line.strip() if line else None

    def note_billing(self):
        if not self._noted:
            self.out(PLAN_NOTE if self.claude_binary else BILLING_NOTE)
            self._noted = True

    def load_travel_data(self, brief: TripBrief, announce: bool = True):
        """Fetch live flights and hotels for this brief, if live data is on."""
        if not self.live:
            if announce:
                self.out(f"Using sample travel data. Set {live.KEY_ENV} for live flights and hotels.")
            return
        if announce:
            self.out("Searching live flights and hotels...")
        self.data = live.load_live(self.sample, brief, live.SerpApi(self.api_key, self.conn))

    def agent_context(self) -> base.AgentContext:
        return base.AgentContext(self.llm, self.config, self.data, RunBudget.from_config(self.config))

    def trip(self, trip_id: str) -> db.Trip:
        trip = db.TripRepo(self.conn).get(trip_id)
        if trip is None:
            raise CliError(f"no trip with ID {trip_id}")
        return trip

    def preferences(self) -> dict:
        return db.PrefsRepo(self.conn).get_all()

    # --- data and preferences ---

    def data_check(self) -> int:
        d = self.data
        self.out(f"places.json: {len(d.places)}")
        self.out(f"flights.json: {len(d.flights.schedules)}")
        self.out(f"stays.json: {len(d.stays)}")
        self.out(f"activities.json: {len(d.activities)}")
        self.out(f"travel_times.json: {sum(len(v) for v in d.travel_times.values())}")
        return EXIT_OK

    def prefs(self) -> int:
        repo = db.PrefsRepo(self.conn)
        if self.args.action == "set":
            repo.set(self.args.key, self.args.value, set(self.data.places))
            self.out(f"Saved {self.args.key}.")
        elif self.args.action == "unset":
            self.out(f"Removed {self.args.key}." if repo.unset(self.args.key) else f"{self.args.key} was not set.")
        else:
            values = repo.get_all()
            for key, value in values.items():
                self.out(f"{key} = {json.dumps(value, ensure_ascii=False)}")
            if not values:
                self.out("No preferences saved.")
        return EXIT_OK

    # --- intake ---

    def collect_brief(self, request: str | None, no_input: bool) -> TripBrief:
        if not request:
            if no_input:
                raise CliError("a request is required with --no-input")
            request = self.ask("Describe your trip:")
            if not request:
                raise CliError("no request given")
        self.note_billing()
        ctx, prefs = self.agent_context(), self.preferences()
        transcript: list[dict] = []
        output = intake.parse(
            ctx, today=self.today, request=request, transcript=transcript, draft=None, preferences=prefs)
        rounds = 0
        while True:
            brief, missing = intake.complete(output.brief, prefs, self.config.costs.include_daily_spend, request)
            if brief:
                return brief
            questions = intake.questions_for(missing, output.questions, self.city_names())
            if no_input or rounds >= self.config.limits.max_intake_rounds:
                raise CliError("still missing: " + ", ".join(missing))
            for q in questions:
                choices = f" ({' / '.join(q.choices)})" if q.choices else ""
                answer = self.ask(f"{q.question}{choices}")
                if answer is None:
                    raise CliError("still missing: " + ", ".join(missing))
                transcript.append({"question": q.question, "answer": answer})
            rounds += 1
            output = intake.parse(
                ctx, today=self.today, request=request, transcript=transcript,
                draft=output.brief, preferences=prefs)

    def city_names(self) -> list[str]:
        return [p.city for p in self.data.places.values()]

    def revised(self, brief: TripBrief, change: str) -> TripBrief:
        output = intake.revise(
            self.agent_context(), today=self.today, change=change, brief=brief, preferences=self.preferences())
        draft = output.brief
        if draft.include_daily_spend is None:
            draft.include_daily_spend = brief.include_daily_spend
        new, missing = intake.complete(draft, {}, brief.include_daily_spend, brief.raw_request)
        if not new:
            raise CliError("that change left the brief incomplete: " + ", ".join(missing))
        return new

    @staticmethod
    def removes_accessibility(old: TripBrief, new: TripBrief) -> bool:
        def needs(b):
            return {(c.kind, c.tag) for c in b.hard
                    if c.kind == ConstraintKind.accessibility or c.tag == "step_free"}

        return not needs(old) <= needs(new)

    def confirm_accessibility(self, old: TripBrief, new: TripBrief) -> bool:
        if not self.removes_accessibility(old, new):
            return True
        return self.ask("This removes an accessibility requirement. Continue? [y/N]") == "y"

    def save_trip(self, brief: TripBrief) -> str:
        title = getattr(self.args, "title", None) or (
            f"{render.city(self.data, brief.destination)} {brief.depart_date:%b %Y}")
        return db.TripRepo(self.conn).create(title, brief)

    def brief(self) -> int:
        brief = self.collect_brief(self.args.request, self.args.no_input)
        trip_id = self.save_trip(brief)
        self.out(render.brief_summary(brief, self.data))
        self.out(f"Saved trip {trip_id}.")
        return EXIT_OK

    # --- trips ---

    def trips(self) -> int:
        repo = db.TripRepo(self.conn)
        if self.args.action == "list":
            trips = repo.list()
            for t in trips:
                self.out(f"{t.id}  {t.status:<12}{t.title}")
            if not trips:
                self.out("No saved trips.")
            return EXIT_OK
        trip = self.trip(self.args.id)
        if self.args.action == "delete":
            if not self.args.yes and self.ask(f"Delete trip '{trip.title}'? [y/N]") != "y":
                self.out("Not deleted.")
                return EXIT_OK
            repo.delete(trip.id)
            self.out(f"Deleted {trip.id}.")
            return EXIT_OK
        self.out(f"{trip.id}: {trip.title} ({trip.status})")
        self.out(render.brief_summary(trip.brief, self.data))
        for run in db.RunRepo(self.conn).list_for_trip(trip.id):
            self.out(f"\nRun {run['id']}: {run['outcome']}")
            itineraries = db.ItineraryRepo(self.conn).list_for_run(run["id"])
            if itineraries:
                self.out(render.options_block(itineraries))
        return EXIT_OK

    def debug(self) -> int:
        brief = self.trip(self.args.id).brief
        self.load_travel_data(brief, announce=False)
        ctx = self.agent_context()
        outbound = mock.search_flights(self.data, brief.origin, brief.destination, brief.depart_date)
        arrivals = list(dict.fromkeys(f.arrive_date for f in outbound)) or [brief.depart_date]
        resolved = []
        if self.args.agent == "flight":
            proposal = flight_agent.propose(ctx, brief).output
            resolved = [mock.get_flight(self.data, o.option_id) for o in proposal.outbound + proposal.inbound]
        elif self.args.agent == "stay":
            proposal = stay_agent.propose(ctx, brief, arrivals).output
            resolved = [mock.get_stay(self.data, o.option_id, brief.travellers.total) for o in proposal.options]
        else:
            inbound = mock.search_flights(self.data, brief.destination, brief.origin, brief.return_date)
            stays = mock.search_stays(
                self.data, brief.destination, arrivals[0], brief.return_date, brief.travellers.total)
            proposal = activity_agent.propose(
                ctx, brief, outbound[0] if outbound else None, inbound[0] if inbound else None,
                stays[0] if stays else None).output
            ids = dict.fromkeys(i.activity_id for p in proposal.plans for d in p.days for i in d.items)
            resolved = [self.data.activities[i] for i in ids]
        self.out(json.dumps(
            {"proposal": proposal.model_dump(mode="json"), "options": [r.model_dump(mode="json") for r in resolved]},
            indent=2, ensure_ascii=False))
        return EXIT_OK

    # --- negotiation ---

    def run_negotiation(self, trip_id: str, brief: TripBrief, progress: bool = True):
        if progress:
            self.note_billing()
        self.load_travel_data(brief, announce=progress)
        deps = coordinator.Deps(self.config, self.data, self.conn, self.llm, self.today)
        return coordinator.negotiate(trip_id, brief, deps, self.out if progress else None)

    @staticmethod
    def exit_for(result) -> int:
        if result.itineraries:
            return EXIT_OK
        return EXIT_COST if result.outcome == "cost_limit" else EXIT_NO_PLAN

    def negotiate(self) -> int:
        trip = self.trip(self.args.id)
        result = self.run_negotiation(trip.id, trip.brief, progress=not self.args.json)
        self.out(result.model_dump_json(indent=2) if self.args.json else render.result_block(result))
        return self.exit_for(result)

    def history(self) -> int:
        trip = self.trip(self.args.id)
        runs = db.RunRepo(self.conn)
        if not self.args.run:
            found = runs.list_for_trip(trip.id)
            for r in found:
                self.out(
                    f"{r['id']}  {r['outcome'] or 'unfinished':<12}rounds {r['rounds']}  calls {r['llm_calls']}  "
                    f"est. ${r['est_cost_usd']:.2f}")
            if not found:
                self.out("No runs yet.")
            return EXIT_OK
        run = runs.get(self.args.run)
        if run is None or run["trip_id"] != trip.id:
            raise CliError(f"no run {self.args.run} for trip {trip.id}")
        for event in runs.events(run["id"]):
            self.out(render.history_line(event, self.data))
        return EXIT_OK

    # --- interactive planning ---

    def plan(self) -> int:
        brief = self.collect_brief(self.args.request, self.args.no_input)
        while not self.args.no_input:
            self.out(render.brief_summary(brief, self.data))
            answer = self.ask("Use this brief? [y, q, or describe a change]")
            if answer in (None, "q"):
                return EXIT_OK
            if answer.lower() in ("y", "yes"):
                break
            if answer:
                new = self.revised(brief, answer)
                self.out(render.brief_diff(brief, new, self.data))
                if self.confirm_accessibility(brief, new):
                    brief = new
        trip_id = self.save_trip(brief)
        self.out(f"Saved trip {trip_id}.")
        result = self.run_negotiation(trip_id, brief)
        self.out(render.result_block(result))
        if self.args.no_input:
            return self.exit_for(result)
        return self.menu(trip_id, brief, result)

    def menu(self, trip_id: str, brief: TripBrief, result) -> int:
        while True:
            relax = render.relax_options(result)
            if result.itineraries:
                letters = "/".join(i.letter for i in result.itineraries)
                answer = self.ask(f"[{letters}] choose  [d {result.itineraries[0].letter}] details  [c] change  [q] quit:")
            else:
                hint = f"[1-{len(relax)}] relax  " if relax else ""
                answer = self.ask(f"{hint}[c] describe another change  [q] quit:")
            if answer in (None, "q"):
                return self.exit_for(result)
            by_letter = {i.letter: i for i in result.itineraries}
            command, _, argument = answer.partition(" ")
            new = None
            if command.upper() in by_letter and not argument:
                chosen = by_letter[command.upper()]
                db.TripRepo(self.conn).choose(trip_id, chosen.id)
                self.out(f"Chose option {chosen.letter}. Export it with: trip-planner export {trip_id}")
                return EXIT_OK
            if command == "d" and argument.upper() in by_letter:
                self.out("\n".join(render.itinerary_sections(by_letter[argument.upper()], brief, self.data)))
                continue
            if command == "c":
                change = argument or self.ask("What should change?")
                if not change:
                    continue
                new = self.revised(brief, change)
                self.out(render.brief_diff(brief, new, self.data))
                if not self.confirm_accessibility(brief, new) or self.ask("Plan again? [y/N]") != "y":
                    continue
            elif not result.itineraries and command.isdigit() and 1 <= int(command) <= len(relax):
                new = coordinator.apply_patch(brief, relax[int(command) - 1].patch)
            else:
                self.out("I did not understand that.")
                continue
            brief = new
            db.TripRepo(self.conn).update_brief(trip_id, brief)
            result = self.run_negotiation(trip_id, brief)
            self.out(render.result_block(result))

    def revise(self) -> int:
        trip = self.trip(self.args.id)
        self.note_billing()
        new = self.revised(trip.brief, self.args.change)
        self.out(render.brief_diff(trip.brief, new, self.data))
        if not self.confirm_accessibility(trip.brief, new) or self.ask("Plan again with this brief? [y/N]") != "y":
            self.out("Nothing changed.")
            return EXIT_OK
        db.TripRepo(self.conn).update_brief(trip.id, new)
        result = self.run_negotiation(trip.id, new)
        self.out(render.result_block(result))
        return self.exit_for(result)

    def find_itinerary(self, trip: db.Trip, wanted: str):
        repo = db.ItineraryRepo(self.conn)
        if len(wanted) == 1:
            runs = db.RunRepo(self.conn).list_for_trip(trip.id)
            if runs:
                for it in repo.list_for_run(runs[-1]["id"]):
                    if it.letter == wanted.upper():
                        return it
        elif found := repo.get(wanted, trip.id):
            return found
        raise CliError(f"no option {wanted} for trip {trip.id}")

    def choose(self) -> int:
        trip = self.trip(self.args.id)
        chosen = self.find_itinerary(trip, self.args.itinerary)
        db.TripRepo(self.conn).choose(trip.id, chosen.id)
        self.out(f"Chose option {chosen.letter} for {trip.title}.")
        return EXIT_OK

    def export_text(self, trip: db.Trip, wanted: str | None = None) -> str:
        chosen = self.find_itinerary(trip, wanted or trip.chosen_itinerary_id or "A")
        run_brief = trip.brief
        row = self.conn.execute(
            "SELECT r.brief_json FROM itineraries i JOIN negotiation_runs r ON r.id = i.run_id WHERE i.id = ?",
            (chosen.id,)).fetchone()
        if row:
            run_brief = TripBrief.model_validate_json(row[0])
        return render.markdown(trip.title, trip.status, run_brief, chosen, self.data)

    def export(self) -> int:
        text = self.export_text(self.trip(self.args.id), self.args.itinerary)
        if self.args.output:
            with open(self.args.output, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.out(f"Wrote {self.args.output}.")
        else:
            self.stdout.write(text)
        return EXIT_OK

    def serve(self) -> int:
        from . import web

        self.out(f"Trip planner is running at http://127.0.0.1:{self.args.port} (this computer only). Ctrl-C stops it.")
        try:
            web.serve(self.args, self.args.port, self.llm_override, self.today)
        except KeyboardInterrupt:
            pass
        return EXIT_OK

    def run(self) -> int:
        command = self.args.command
        if command == "data":
            return self.data_check()
        return getattr(self, command)()


def main(argv=None, *, llm=None, today=None, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return e.code or EXIT_OK
    level = logging.WARNING if not args.verbose else logging.INFO if args.verbose == 1 else logging.DEBUG
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("trip_planner").setLevel(level)

    def fail(message: str, code: int) -> int:
        print(f"Error: {message}", file=sys.stderr)
        return code

    app = None
    try:
        app = App(args, llm, today, stdin, stdout)
        return app.run()
    except (CliError, ConfigError, DataError, db.PreferenceError) as e:
        return fail(str(e), EXIT_ERROR)
    except sqlite3.Error as e:
        return fail(f"database error during '{args.command}': {e}", EXIT_ERROR)
    except LLMAuthError as e:
        return fail(str(e), EXIT_API)
    except (AgentRefusalError, AgentOutputError) as e:
        if args.command in ("brief", "plan", "revise"):
            return fail(f"your request could not be processed; please rephrase it. ({e})", EXIT_ERROR)
        return fail(str(e), EXIT_API)
    except (LLMError, live.LiveDataError) as e:
        return fail(str(e), EXIT_API)
    except CostLimitReached as e:
        return fail(str(e), EXIT_COST)
    except OSError as e:
        return fail(str(e), EXIT_ERROR)
    except KeyboardInterrupt:
        return fail("interrupted", EXIT_INTERRUPTED)
    finally:
        if app:
            app.close()


if __name__ == "__main__":
    sys.exit(main())
