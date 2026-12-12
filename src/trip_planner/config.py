"""Configuration (SPEC section 11)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ModelName = Literal["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class ConfigError(Exception):
    pass


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelsSection(_Section):
    default: ModelName = "claude-opus-5-5"


class AgentSection(_Section):
    model: ModelName | None = None
    effort: Effort | None = None
    max_tokens: int | None = Field(default=None, gt=0)


class AgentsSection(_Section):
    intake: AgentSection = Field(default_factory=AgentSection)
    flight: AgentSection = Field(default_factory=AgentSection)
    stay: AgentSection = Field(default_factory=AgentSection)
    activity: AgentSection = Field(default_factory=AgentSection)


class ApiSection(_Section):
    # auto: your Claude Code sign-in if Claude Code is installed, otherwise the API
    backend: Literal["auto", "api", "claude_code"] = "auto"
    max_retries: int = Field(default=2, ge=0)
    timeout_s: float = Field(default=600, gt=0)
    fallbacks: Literal["default", "off"] = "default"


class NegotiationSection(_Section):
    max_rounds: int = Field(default=3, ge=1)
    min_options: int = Field(default=2, ge=1)
    options_to_present: int = Field(default=3, ge=1, le=3)
    k_out: int = Field(default=3, ge=1)
    k_in: int = Field(default=3, ge=1)
    k_stay: int = Field(default=5, ge=1)
    criteria_weight: float = Field(default=0.7, ge=0, le=1)


class LimitsSection(_Section):
    max_tool_iterations: int = Field(default=8, ge=1)
    max_llm_calls_per_run: int = Field(default=40, ge=1)
    max_cost_usd_per_run: float = Field(default=3.0, gt=0)
    max_intake_rounds: int = Field(default=3, ge=0)


class CostsSection(_Section):
    include_daily_spend: bool = True


class Price(_Section):
    input: float
    output: float


class StorageSection(_Section):
    db_path: str = "~/.trip-planner/trips.db"


class DataSection(_Section):
    mock_dir: str = "data/mock"
    # auto: live when SERPAPI_API_KEY is set, otherwise sample data
    source: Literal["auto", "mock", "live"] = "auto"


_AGENT_DEFAULTS = {
    "intake": ("low", 16000),
    "flight": ("medium", 32000),
    "stay": ("medium", 32000),
    "activity": ("medium", 32000),
}


class AgentSettings(_Section):
    model: str
    effort: str
    max_tokens: int


class Config(_Section):
    models: ModelsSection = Field(default_factory=ModelsSection)
    agents: AgentsSection = Field(default_factory=AgentsSection)
    api: ApiSection = Field(default_factory=ApiSection)
    negotiation: NegotiationSection = Field(default_factory=NegotiationSection)
    limits: LimitsSection = Field(default_factory=LimitsSection)
    costs: CostsSection = Field(default_factory=CostsSection)
    pricing: dict[str, Price] = Field(default_factory=dict)
    storage: StorageSection = Field(default_factory=StorageSection)
    data: DataSection = Field(default_factory=DataSection)

    @model_validator(mode="after")
    def _default_prices(self):
        defaults = {
            "claude-opus-5-5": Price(input=4.0, output=20.0),
            "claude-sonnet-5-5": Price(input=2.0, output=10.0),
            "claude-haiku-5-5": Price(input=0.10, output=0.50),
        }
        self.pricing = {**defaults, **self.pricing}
        return self

    def agent(self, name: str) -> AgentSettings:
        section: AgentSection = getattr(self.agents, name)
        effort, max_tokens = _AGENT_DEFAULTS[name]
        return AgentSettings(
            model=section.model or self.models.default,
            effort=section.effort or effort,
            max_tokens=section.max_tokens or max_tokens,
        )


def load_config(path: str | None = None, env: dict[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    explicit = path or env.get("TRIP_PLANNER_CONFIG")
    if explicit:
        found = Path(explicit).expanduser()
        if not found.is_file():
            raise ConfigError(f"config file not found: {found}")
    else:
        candidates = [Path("trip-planner.toml"), Path("~/.trip-planner/config.toml").expanduser()]
        found = next((c for c in candidates if c.is_file()), None)

    raw: dict = {}
    if found:
        try:
            raw = tomllib.loads(found.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{found}: {e}") from e
    try:
        config = Config.model_validate(raw)
    except ValidationError as e:
        lines = [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]
        raise ConfigError("invalid config\n  " + "\n  ".join(lines)) from e

    if env.get("TRIP_PLANNER_DB"):
        config.storage.db_path = env["TRIP_PLANNER_DB"]
    return config
