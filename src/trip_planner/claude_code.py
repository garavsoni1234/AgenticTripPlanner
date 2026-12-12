"""Run the agents through the user's own Claude Code sign-in (`claude -p`).

For personal use with your own subscription only. API keys are removed from the
child process, so these calls can never be billed to the API by accident.
Claude Code cannot call this app's search functions, so the app runs the
searches itself and includes the results with each request.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from .config import Config
from .llm import (
    AgentOutputError,
    AgentRefusalError,
    AgentResult,
    LLMAuthError,
    LLMRequestError,
    LLMUnavailableError,
    add_usage,
    check_output,
    to_strict_schema,
)
from .models import UsageTotals

log = logging.getLogger("trip_planner.claude_code")

DEFAULT_MODEL = "claude-sonnet-5-5"  # lighter on plan limits than the API default
NO_TOOLS_NOTE = (
    "\n\nYou cannot call tools in this session. The app has already run the searches for you: "
    "use the results in `search_results`, and refer only to IDs that appear there."
)
_NOT_SIGNED_IN = "Claude Code is not signed in with a Claude plan. Run `claude auth login`, then try again."


def find_binary() -> str | None:
    """CLAUDE_BIN, then `claude` on PATH, then the copy inside the VS Code extension."""
    if configured := os.environ.get("CLAUDE_BIN"):
        return configured
    if found := shutil.which("claude"):
        return found
    bundled = Path("~/.vscode/extensions").expanduser().glob(
        "anthropic.claude-code-*/resources/native-binary/claude")

    def version(path: Path) -> list[int]:
        text = path.parents[2].name.removeprefix("anthropic.claude-code-").split("-")[0]
        return [int(part) for part in text.split(".") if part.isdigit()]

    newest = max(bundled, key=version, default=None)
    return str(newest) if newest else None


def child_env() -> dict[str, str]:
    blocked = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDECODE", "SERPAPI_API_KEY",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"}
    return {k: v for k, v in os.environ.items() if k not in blocked}


class ClaudeCodeLLM:
    def __init__(self, config: Config, binary: str, runner: Callable = subprocess.run):
        self.config, self.binary, self.runner = config, binary, runner
        self._signed_in = False

    def _model(self, agent: str) -> str:
        chosen = getattr(self.config.agents, agent).model
        if chosen:
            return chosen
        models = self.config.models
        return models.default if "default" in models.model_fields_set else DEFAULT_MODEL

    def _run(self, args: list[str], stdin: str = "") -> subprocess.CompletedProcess:
        try:
            with tempfile.TemporaryDirectory() as folder:  # keeps project files out of the session
                return self.runner(
                    [self.binary, *args], input=stdin, capture_output=True, text=True,
                    timeout=self.config.api.timeout_s, cwd=folder, env=child_env(),
                )
        except FileNotFoundError:
            raise LLMRequestError(f"Claude Code was not found at {self.binary}") from None
        except subprocess.TimeoutExpired:
            raise LLMUnavailableError("Claude Code did not answer in time") from None

    def _check_sign_in(self) -> None:
        """Refuse to run on anything but a subscription, so nothing is billed unexpectedly."""
        if self._signed_in:
            return
        try:
            status = json.loads(self._run(["auth", "status"]).stdout)
        except ValueError:
            raise LLMAuthError(_NOT_SIGNED_IN) from None
        if (not status.get("loggedIn") or not status.get("subscriptionType")
                or status.get("apiProvider", "firstParty") != "firstParty"):
            raise LLMAuthError(_NOT_SIGNED_IN)
        self._signed_in = True

    def _search_results(self, tools, payload: dict) -> dict:
        if payload.get("call") == "critique":
            return {}
        results = {}
        for tool in tools:
            if tool.prefetch and (found := tool.prefetch(payload)) is not None:
                results[tool.name] = found
        return results

    def run(self, *, agent, call, system, user, output_model, tools, validate, budget) -> AgentResult:
        self._check_sign_in()
        agent = str(agent)
        model = self._model(agent)
        payload = json.loads(user)
        if found := self._search_results(tools, payload):
            payload["search_results"] = found
        prompt = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        args = [
            "-p", "--output-format", "json",
            "--model", model,
            "--effort", self.config.agent(agent).effort,
            "--system-prompt", system + (NO_TOOLS_NOTE if tools else ""),
            "--json-schema", json.dumps(to_strict_schema(output_model)),
            "--tools", "", "--safe-mode", "--strict-mcp-config",
            "--no-session-persistence", "--disable-slash-commands",
        ]
        usage = UsageTotals()
        message = prompt
        for attempt in (1, 2):
            budget.check()
            reply = self._reply(self._run(args, message))
            u = reply.get("usage") or {}
            one = UsageTotals(
                calls=1,
                input_tokens=sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
                output_tokens=u.get("output_tokens") or 0,
                est_cost_usd=0.0,  # covered by the subscription
            )
            budget.add(one)
            add_usage(usage, one)
            log.info("%s %s: %s tokens in, %s out", agent, call, one.input_tokens, one.output_tokens)
            raw = reply.get("structured_output")
            raw = json.dumps(raw) if raw is not None else reply.get("result", "")
            output, errors = check_output(output_model, raw, validate)
            if output is not None:
                return AgentResult(output, usage, model, model, [reply.get("session_id", "")],
                                   reply.get("stop_reason") or "end_turn", attempt)
            message = (f"{prompt}\n\nYour previous answer was:\n{raw}\n\nIt was invalid:\n"
                       + "\n".join(f"- {e}" for e in errors) + "\nReturn a corrected answer.")
        raise AgentOutputError(f"{agent} {call}: " + "; ".join(errors))

    def _reply(self, done: subprocess.CompletedProcess) -> dict:
        try:
            reply = json.loads(done.stdout)
        except ValueError:
            detail = (done.stderr or done.stdout or "no output").strip()[:300]
            raise LLMUnavailableError(f"Claude Code failed: {detail}") from None
        if reply.get("stop_reason") == "refusal":
            raise AgentRefusalError(None)
        if reply.get("is_error") or done.returncode != 0:
            detail = str(reply.get("result") or reply.get("subtype") or "unknown error")[:300]
            if "/login" in detail or "authenticat" in detail.lower():
                raise LLMAuthError(_NOT_SIGNED_IN)
            raise LLMUnavailableError(f"Claude Code: {detail}")
        return reply
