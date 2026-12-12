import datetime as dt
import json
from pathlib import Path

import pytest

from trip_planner import coordinator, db
from trip_planner.config import Config
from trip_planner.data import load_data
from trip_planner.llm import FakeLLM
from trip_planner.models import TripBrief

ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def no_live_key(monkeypatch):
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)


FIXTURES = Path(__file__).parent / "fixtures"
TODAY = dt.date(2027, 1, 15)


@pytest.fixture(scope="session")
def data():
    return load_data(ROOT / "data" / "mock")


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "trips.db")
    yield connection
    connection.close()


def load_brief(name="lisbon", **changes) -> TripBrief:
    values = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return TripBrief.model_validate({**values, **changes})


@pytest.fixture
def brief():
    return load_brief()


@pytest.fixture
def run(data, conn):
    """Negotiate a brief against a FakeLLM script."""
    def go(script, brief=None, config=None):
        brief = brief or load_brief()
        llm = FakeLLM(script)
        trip_id = db.TripRepo(conn).create("Test", brief)
        deps = coordinator.Deps(config or Config(), data, conn, llm, TODAY)
        return coordinator.negotiate(trip_id, brief, deps), llm, trip_id
    return go
