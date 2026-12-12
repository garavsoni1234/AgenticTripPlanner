"""The Claude Code backend, with a stand-in for the `claude` program."""

import json
from subprocess import CompletedProcess

import pytest
from conftest import load_brief
from helpers import flights

from trip_planner import claude_code, llm
from trip_planner.agents import base, flight
from trip_planner.config import Config
from trip_planner.models import FlightProposal

SIGNED_IN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro"}


def runner(*replies, status=SIGNED_IN):
    calls, queue = [], list(replies)

    def run(command, **kwargs):
        calls.append((command, kwargs))
        body = status if command[1:3] == ["auth", "status"] else queue.pop(0)
        return CompletedProcess(command, 0, json.dumps(body), "")

    run.calls = calls
    return run


def answer(output):
    return {"is_error": False, "stop_reason": "tool_use", "structured_output": output,
            "usage": {"input_tokens": 10, "output_tokens": 5}}


def propose(data, run, config=None):
    client = claude_code.ClaudeCodeLLM(config or Config(), "claude", runner=run)
    ctx = base.AgentContext(client, Config(), data, llm.RunBudget(40, 3))
    return flight.propose(ctx, load_brief())


def test_searches_are_sent_and_keys_are_not(data, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    run = runner(answer(flights().model_dump(mode="json")))
    result = propose(data, run)
    assert isinstance(result.output, FlightProposal) and result.usage.est_cost_usd == 0
    command, kwargs = run.calls[1]
    assert "ANTHROPIC_API_KEY" not in kwargs["env"] and command[command.index("--tools") + 1] == ""
    assert command[command.index("--model") + 1] == claude_code.DEFAULT_MODEL
    sent = json.loads(kwargs["input"])
    assert sent["search_results"]["search_flights"]["outbound"]


def test_chosen_model_is_respected(data):
    run = runner(answer(flights().model_dump(mode="json")))
    propose(data, run, Config.model_validate({"models": {"default": "claude-opus-5-5"}}))
    command = run.calls[1][0]
    assert command[command.index("--model") + 1] == "claude-opus-5-5"


def test_one_repair_then_error(data):
    good = answer(flights().model_dump(mode="json"))
    assert propose(data, runner(answer({"nope": 1}), good)).attempts == 2
    with pytest.raises(llm.AgentOutputError):
        propose(data, runner(answer({"nope": 1}), answer({"nope": 1})))


def test_refuses_without_a_subscription(data):
    with pytest.raises(llm.LLMAuthError):
        propose(data, runner(status={"loggedIn": True, "authMethod": "api_key"}))


def test_usage_limit_is_reported(data):
    with pytest.raises(llm.LLMUnavailableError, match="limit reached"):
        propose(data, runner({"is_error": True, "result": "Usage limit reached"}))
