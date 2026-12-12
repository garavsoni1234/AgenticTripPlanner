"""Claude API access (SPEC section 10), plus a fake client for tests."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from .config import Config
from .models import AgentName, UsageTotals

log = logging.getLogger("trip_planner.llm")
T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
BUDGET_USED_UP = "Tool budget used up. Return your final answer now."


class LLMError(Exception):
    pass


class LLMAuthError(LLMError):
    pass


class LLMUnavailableError(LLMError):
    pass


class LLMRequestError(LLMError):
    pass


class AgentOutputError(LLMError):
    pass


class AgentRefusalError(LLMError):
    def __init__(self, category: str | None = None):
        self.category = category
        super().__init__(f"the request was declined ({category or 'no category given'})")


class CostLimitReached(Exception):
    pass


class ToolInputError(Exception):
    pass


@dataclass
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[BaseModel], Any]
    # Results to hand over up front, for a client that cannot call tools. Takes the request payload.
    prefetch: Callable[[dict], Any] | None = None


@dataclass
class RunBudget:
    max_calls: int
    max_cost_usd: float
    usage: UsageTotals = field(default_factory=UsageTotals)

    @classmethod
    def from_config(cls, config: Config) -> RunBudget:
        return cls(config.limits.max_llm_calls_per_run, config.limits.max_cost_usd_per_run)

    def check(self) -> None:
        if self.usage.calls >= self.max_calls:
            raise CostLimitReached(f"model call limit of {self.max_calls} reached")
        if self.usage.est_cost_usd >= self.max_cost_usd:
            raise CostLimitReached(f"cost limit of ${self.max_cost_usd:.2f} reached")

    def add(self, usage: UsageTotals) -> None:
        add_usage(self.usage, usage)


def add_usage(total: UsageTotals, one: UsageTotals) -> None:
    total.calls += one.calls
    total.input_tokens += one.input_tokens
    total.output_tokens += one.output_tokens
    total.est_cost_usd += one.est_cost_usd


@dataclass
class AgentResult(Generic[T]):
    output: T
    usage: UsageTotals
    model_requested: str
    model_served: str
    request_ids: list[str]
    stop_reason: str = "end_turn"
    attempts: int = 1


class LLMClient(Protocol):
    def run(
        self, *, agent: AgentName, call: str, system: str, user: str, output_model: type[T],
        tools: list[ToolSpec], validate: Callable[[T], list[str]] | None, budget: RunBudget,
    ) -> AgentResult[T]: ...


# --- schema conversion ---

_DROP = {
    "title", "default", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "minLength", "maxLength", "pattern", "maxItems",
}
_FORMATS = {"date", "time", "date-time"}


def to_strict_schema(model: type[BaseModel]) -> dict:
    def walk(node):
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {}
        for key, value in node.items():
            if key in _DROP or (key == "minItems" and value not in (0, 1)):
                continue
            if key == "format" and value not in _FORMATS:
                continue
            if key in ("properties", "$defs"):
                # keys here are field and model names, not schema keywords
                out[key] = {name: walk(sub) for name, sub in value.items()}
            else:
                out[key] = walk(value)
        if out.get("type") == "object" or "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out

    return walk(model.model_json_schema())


# --- helpers shared by both clients ---


def run_tool(tools: list[ToolSpec], name: str, arguments: Any) -> tuple[str, bool]:
    """Validate and run one tool call. Returns (content, is_error)."""
    spec = next((t for t in tools if t.name == name), None)
    if spec is None:
        return f"unknown tool {name}", True
    try:
        parsed = spec.input_model.model_validate(arguments)
    except ValidationError as e:
        errors = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        return f"INVALID_INPUT: {errors}", True
    try:
        result = spec.handler(parsed)
    except ToolInputError as e:
        return str(e), True
    return json.dumps(result, default=str, ensure_ascii=False), False


def check_output(
    output_model: type[T], raw: str | BaseModel, validate: Callable[[T], list[str]] | None
) -> tuple[T | None, list[str]]:
    try:
        if isinstance(raw, str):
            output = output_model.model_validate_json(raw)
        else:
            output = output_model.model_validate(raw.model_dump())
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, x['loc'])) or 'output'}: {x['msg']}" for x in e.errors()]
    errors = validate(output) if validate else []
    return (None, errors) if errors else (output, [])


def repair_message(errors: list[str]) -> str:
    return "Your output was invalid:\n" + "\n".join(f"- {e}" for e in errors) + "\nReturn the corrected JSON only."


# --- real client ---


class AnthropicLLM:
    def __init__(self, config: Config, client: Any = None):
        self.config = config
        self.client = client or anthropic.Anthropic(
            max_retries=config.api.max_retries, timeout=config.api.timeout_s
        )

    def run(self, *, agent, call, system, user, output_model, tools, validate, budget) -> AgentResult:
        settings = self.config.agent(str(agent))
        messages: list[dict] = [{"role": "user", "content": user}]
        usage = UsageTotals()
        request_ids: list[str] = []
        served = settings.model
        max_tokens = settings.max_tokens
        iterations = 0
        attempts = 1
        repaired = grown = False
        tool_choice = None

        while True:
            budget.check()
            msg = self._request(settings, system, messages, output_model, tools, max_tokens, tool_choice)
            tool_choice = None
            served = getattr(msg, "model", None) or settings.model
            if request_id := getattr(msg, "_request_id", None):
                request_ids.append(request_id)
            one = self._usage(msg, served)
            budget.add(one)
            add_usage(usage, one)
            stop = msg.stop_reason
            log.info("%s %s: %s tokens in, %s out (%s)", agent, call, one.input_tokens, one.output_tokens, stop)

            if stop == "refusal":
                details = getattr(msg, "stop_details", None)
                raise AgentRefusalError(getattr(details, "category", None) if details else None)
            if stop == "max_tokens":
                if grown:
                    raise AgentOutputError(f"{agent} {call}: output was cut off twice")
                grown = True
                attempts += 1
                max_tokens = max(min(2 * max_tokens, 64000), max_tokens)
                messages = [{"role": "user", "content": user}]
                iterations = 0
                continue
            if stop == "tool_use":
                results = []
                for block in msg.content:
                    if block.type == "tool_use":
                        content, is_error = run_tool(tools, block.name, block.input)
                        result = {"type": "tool_result", "tool_use_id": block.id, "content": content}
                        if is_error:
                            result["is_error"] = True
                        results.append(result)
                if iterations >= self.config.limits.max_tool_iterations:
                    if iterations > self.config.limits.max_tool_iterations:
                        raise AgentOutputError(f"{agent} {call}: kept calling tools after the limit")
                    results.append({"type": "text", "text": BUDGET_USED_UP})
                    tool_choice = {"type": "none"}
                messages += [{"role": "assistant", "content": msg.content}, {"role": "user", "content": results}]
                iterations += 1
                continue
            if stop == "pause_turn":
                iterations += 1
                if iterations > self.config.limits.max_tool_iterations:
                    raise AgentOutputError(f"{agent} {call}: paused too many times")
                messages.append({"role": "assistant", "content": msg.content})
                continue

            text = "".join(b.text for b in msg.content if b.type == "text")
            output, errors = check_output(output_model, text, validate)
            if output is not None:
                return AgentResult(output, usage, settings.model, served, request_ids, stop, attempts)
            if repaired:
                raise AgentOutputError(f"{agent} {call}: " + "; ".join(errors))
            repaired = True
            attempts += 1
            messages += [
                {"role": "assistant", "content": msg.content},
                {"role": "user", "content": repair_message(errors)},
            ]

    def _usage(self, msg, served: str) -> UsageTotals:
        u = msg.usage
        tokens_in = (
            u.input_tokens
            + (getattr(u, "cache_creation_input_tokens", None) or 0)
            + (getattr(u, "cache_read_input_tokens", None) or 0)
        )
        price = self.config.pricing.get(served)
        if price is None:  # unknown fallback model: assume the dearest known price
            price = max(self.config.pricing.values(), key=lambda p: p.output)
        cost = (tokens_in * price.input + u.output_tokens * price.output) / 1_000_000
        return UsageTotals(calls=1, input_tokens=tokens_in, output_tokens=u.output_tokens, est_cost_usd=cost)

    def _request(self, settings, system, messages, output_model, tools, max_tokens, tool_choice):
        kwargs: dict = {
            "model": settings.model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": copy.copy(messages),
            "output_config": {
                "effort": settings.effort,
                "format": {"type": "json_schema", "schema": to_strict_schema(output_model)},
            },
            "thinking": {"type": "adaptive"},
        }
        if tools:
            kwargs["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "strict": True,
                    "eager_input_streaming": True,
                    "input_schema": to_strict_schema(t.input_model),
                }
                for t in tools
            ]
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        if self.config.api.fallbacks == "default":
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                return stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise LLMAuthError(_NO_CREDENTIALS) from e
        except (anthropic.PermissionDeniedError, anthropic.NotFoundError, anthropic.BadRequestError) as e:
            raise LLMRequestError(f"the API rejected the request ({e.request_id}): {e.message}") from e
        except anthropic.RateLimitError as e:
            raise LLMUnavailableError(f"rate limited ({e.request_id})") from e
        except anthropic.APIStatusError as e:
            raise LLMUnavailableError(f"API error {e.status_code} ({e.request_id})") from e
        except anthropic.APIConnectionError as e:
            raise LLMUnavailableError(f"could not reach the API: {e}") from e
        except ValueError as e:  # unparseable streamed tool input
            raise AgentOutputError(f"the model returned malformed JSON: {e}") from e
        except TypeError as e:
            if "authentication" in str(e).lower():
                raise LLMAuthError(_NO_CREDENTIALS) from e
            raise


_NO_CREDENTIALS = "No valid Claude API credentials. Run `ant auth login` or set ANTHROPIC_API_KEY."


# --- fake client ---


@dataclass
class FakeToolCalls:
    calls: list[tuple[str, dict]]
    then: Any


class FakeLLM:
    """Scripted replacement for AnthropicLLM. Never calls the network."""

    def __init__(self, script: dict[tuple[str, str], list], usage_per_call: UsageTotals | None = None):
        self.script = {k: list(v) for k, v in script.items()}
        self.usage_per_call = usage_per_call or UsageTotals(
            calls=1, input_tokens=100, output_tokens=50, est_cost_usd=0.001
        )
        self.calls: list[tuple[str, str, dict]] = []
        self.tool_results: list[tuple[str, str, bool]] = []

    def run(self, *, agent, call, system, user, output_model, tools, validate, budget) -> AgentResult:
        payload = json.loads(user)
        self.calls.append((str(agent), call, payload))
        usage = UsageTotals()
        for attempt in (1, 2):
            budget.check()
            budget.add(self.usage_per_call)
            add_usage(usage, self.usage_per_call)
            queue = self.script.get((str(agent), call))
            if not queue:
                raise AssertionError(f"FakeLLM has no script left for {agent}/{call}")
            item = queue.pop(0)
            while isinstance(item, FakeToolCalls):
                for name, arguments in item.calls:
                    content, is_error = run_tool(tools, name, arguments)
                    self.tool_results.append((name, content, is_error))
                item = item.then
            if isinstance(item, BaseException):
                raise item
            if callable(item) and not isinstance(item, BaseModel):
                item = item(payload)
            output, errors = check_output(output_model, item, validate)
            if output is not None:
                return AgentResult(output, usage, "fake", "fake", [], "end_turn", attempt)
        raise AgentOutputError(f"{agent} {call}: " + "; ".join(errors))
