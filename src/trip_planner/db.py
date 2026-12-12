"""SQLite storage (SPEC section 8)."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .ids import new_id
from .models import (
    Cents,
    Constraint,
    Criterion,
    InterestTag,
    Itinerary,
    Pace,
    Travellers,
    TripBrief,
    UsageTotals,
)

MIGRATIONS = [
    # 1 (Phase 1)
    """
CREATE TABLE preferences (
  key         TEXT PRIMARY KEY,
  value_json  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE trips (
  id                     TEXT PRIMARY KEY,
  title                  TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('draft','planned','no_feasible','approved')),
  brief_json             TEXT NOT NULL,
  chosen_itinerary_id    TEXT,
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL
);
""",
    # 2 (Phase 3)
    """
CREATE TABLE negotiation_runs (
  id             TEXT PRIMARY KEY,
  trip_id        TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
  brief_json     TEXT NOT NULL,
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  outcome        TEXT CHECK (outcome IN ('settled','max_rounds','stalemate','no_feasible','cost_limit','error')),
  rounds         INTEGER NOT NULL DEFAULT 0,
  llm_calls      INTEGER NOT NULL DEFAULT 0,
  input_tokens   INTEGER NOT NULL DEFAULT 0,
  output_tokens  INTEGER NOT NULL DEFAULT 0,
  est_cost_usd   REAL NOT NULL DEFAULT 0,
  config_json    TEXT NOT NULL,
  error          TEXT
);
CREATE TABLE negotiation_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL REFERENCES negotiation_runs(id) ON DELETE CASCADE,
  seq          INTEGER NOT NULL,
  round        INTEGER NOT NULL,
  phase        TEXT NOT NULL CHECK (phase IN ('propose','counter','assemble','check','objection','critique','settle','llm','error')),
  agent        TEXT NOT NULL,
  kind         TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  UNIQUE (run_id, seq)
);
CREATE TABLE itineraries (
  id              TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES negotiation_runs(id) ON DELETE CASCADE,
  trip_id         TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
  letter          TEXT NOT NULL,
  label           TEXT NOT NULL,
  total_cents     INTEGER NOT NULL,
  score           REAL NOT NULL,
  itinerary_json  TEXT NOT NULL,
  created_at      TEXT NOT NULL
);
CREATE INDEX idx_runs_trip ON negotiation_runs(trip_id);
CREATE INDEX idx_events_run ON negotiation_events(run_id, seq);
CREATE INDEX idx_itin_trip ON itineraries(trip_id);
""",
    # 3 (live search cache)
    """
CREATE TABLE search_cache (
  provider       TEXT NOT NULL,
  query_hash     TEXT NOT NULL,
  query_json     TEXT NOT NULL,
  response_json  TEXT NOT NULL,
  fetched_at     TEXT NOT NULL,
  expires_at     TEXT NOT NULL,
  PRIMARY KEY (provider, query_hash)
);
CREATE INDEX idx_cache_expiry ON search_cache(expires_at);
""",
]


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")


def connect(path: str | Path, target_version: int | None = None) -> sqlite3.Connection:
    if str(path) != ":memory:":
        path = Path(path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, autocommit=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn, target_version)
    return conn


def migrate(conn: sqlite3.Connection, target_version: int | None = None) -> None:
    target = len(MIGRATIONS) if target_version is None else target_version
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for number in range(version + 1, target + 1):
        try:
            conn.executescript(f"BEGIN;\n{MIGRATIONS[number - 1]}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


PREFERENCE_TYPES: dict[str, TypeAdapter] = {
    "default_origin": TypeAdapter(str),
    "default_travellers": TypeAdapter(Travellers),
    "default_budget_cents": TypeAdapter(Cents),
    "default_priorities": TypeAdapter(list[Criterion]),
    "default_pace": TypeAdapter(Pace),
    "default_interests": TypeAdapter(list[InterestTag]),
    "default_hard": TypeAdapter(list[Constraint]),
    "default_soft": TypeAdapter(list[Constraint]),
}


class PreferenceError(Exception):
    pass


class PrefsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get_all(self) -> dict:
        rows = self.conn.execute("SELECT key, value_json FROM preferences ORDER BY key")
        return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def set(self, key: str, raw: str, city_codes: set[str] | None = None) -> None:
        adapter = PREFERENCE_TYPES.get(key)
        if adapter is None:
            raise PreferenceError(f"unknown preference {key!r}; valid keys: {', '.join(PREFERENCE_TYPES)}")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        try:
            parsed = adapter.validate_python(value)
        except ValidationError as e:
            raise PreferenceError(f"invalid value for {key}: {e.errors()[0]['msg']}") from e
        if key == "default_origin" and city_codes is not None and parsed not in city_codes:
            raise PreferenceError(f"unknown city code {parsed!r}; known: {', '.join(sorted(city_codes))}")
        self.conn.execute(
            "INSERT INTO preferences (key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
            (key, adapter.dump_json(parsed).decode(), now()),
        )

    def unset(self, key: str) -> bool:
        return self.conn.execute("DELETE FROM preferences WHERE key = ?", (key,)).rowcount > 0


@dataclass
class Trip:
    id: str
    title: str
    status: str
    brief: TripBrief
    chosen_itinerary_id: str | None
    created_at: str


class TripRepo:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create(self, title: str, brief: TripBrief) -> str:
        trip_id, stamp = new_id("t"), now()
        self.conn.execute(
            "INSERT INTO trips (id, title, status, brief_json, created_at, updated_at) VALUES (?, ?, 'draft', ?, ?, ?)",
            (trip_id, title, brief.model_dump_json(), stamp, stamp),
        )
        return trip_id

    @staticmethod
    def _row(r: sqlite3.Row) -> Trip:
        return Trip(
            r["id"], r["title"], r["status"], TripBrief.model_validate_json(r["brief_json"]),
            r["chosen_itinerary_id"], r["created_at"],
        )

    def get(self, trip_id: str) -> Trip | None:
        r = self.conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> list[Trip]:
        return [self._row(r) for r in self.conn.execute("SELECT * FROM trips ORDER BY created_at")]

    def _update(self, trip_id: str, column: str, value) -> None:
        self.conn.execute(
            f"UPDATE trips SET {column} = ?, updated_at = ? WHERE id = ?", (value, now(), trip_id)
        )

    def update_brief(self, trip_id: str, brief: TripBrief) -> None:
        self._update(trip_id, "brief_json", brief.model_dump_json())

    def set_status(self, trip_id: str, status: str) -> None:
        self._update(trip_id, "status", status)

    def choose(self, trip_id: str, itinerary_id: str) -> None:
        self._update(trip_id, "chosen_itinerary_id", itinerary_id)
        self.set_status(trip_id, "approved")

    def clear_choice(self, trip_id: str) -> None:
        self._update(trip_id, "chosen_itinerary_id", None)

    def delete(self, trip_id: str) -> bool:
        return self.conn.execute("DELETE FROM trips WHERE id = ?", (trip_id,)).rowcount > 0


class RunRepo:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def start(self, trip_id: str, brief: TripBrief, config_json: str, run_id: str | None = None) -> str:
        run_id = run_id or new_id("r")
        self.conn.execute(
            "INSERT INTO negotiation_runs (id, trip_id, brief_json, started_at, config_json) VALUES (?, ?, ?, ?, ?)",
            (run_id, trip_id, brief.model_dump_json(), now(), config_json),
        )
        return run_id

    def add_event(self, run_id: str, round_: int, phase: str, agent: str, kind: str, payload) -> None:
        self.conn.execute(
            "INSERT INTO negotiation_events (run_id, seq, round, phase, agent, kind, payload_json, created_at) "
            "SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?, ? FROM negotiation_events WHERE run_id = ?",
            (run_id, round_, phase, agent, kind, json.dumps(payload, default=str, ensure_ascii=False), now(), run_id),
        )

    def finish(self, run_id: str, outcome: str, rounds: int, usage: UsageTotals, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE negotiation_runs SET finished_at = ?, outcome = ?, rounds = ?, llm_calls = ?, "
            "input_tokens = ?, output_tokens = ?, est_cost_usd = ?, error = ? WHERE id = ?",
            (now(), outcome, rounds, usage.calls, usage.input_tokens, usage.output_tokens,
             usage.est_cost_usd, error, run_id),
        )

    def get(self, run_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM negotiation_runs WHERE id = ?", (run_id,)).fetchone()
        return dict(r) if r else None

    def list_for_trip(self, trip_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM negotiation_runs WHERE trip_id = ? ORDER BY started_at", (trip_id,)
        )
        return [dict(r) for r in rows]

    def events(self, run_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM negotiation_events WHERE run_id = ? ORDER BY seq", (run_id,))
        return [{**dict(r), "payload": json.loads(r["payload_json"])} for r in rows]


class ItineraryRepo:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def save_many(self, run_id: str, trip_id: str, itineraries: list[Itinerary]) -> None:
        for it in itineraries:
            self.conn.execute(
                "INSERT INTO itineraries (id, run_id, trip_id, letter, label, total_cents, score, itinerary_json, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (it.id, run_id, trip_id, it.letter, it.label, it.candidate.cost.total_cents,
                 it.candidate.score.total if it.candidate.score else 0.0, it.model_dump_json(), now()),
            )

    def list_for_run(self, run_id: str) -> list[Itinerary]:
        rows = self.conn.execute(
            "SELECT itinerary_json FROM itineraries WHERE run_id = ? ORDER BY letter", (run_id,)
        )
        return [Itinerary.model_validate_json(r[0]) for r in rows]

    def get(self, itinerary_id: str, trip_id: str) -> Itinerary | None:
        r = self.conn.execute(
            "SELECT itinerary_json FROM itineraries WHERE id = ? AND trip_id = ?", (itinerary_id, trip_id)
        ).fetchone()
        return Itinerary.model_validate_json(r[0]) if r else None
