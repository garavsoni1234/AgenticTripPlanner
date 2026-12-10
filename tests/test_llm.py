from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from trip_planner import llm
from trip_planner.config import Config
from trip_planner.models import Model


class Answer(Model):
    value: int


class AddInput(Model):
    x: int


TOOL = llm.ToolSpec("add", "adds one", AddInput, lambda a: {"y": a.x + 1})


def usage():
    return NS(input_tokens=10, output_tokens=5, cache_creation_input_tokens=None, cache_read_input_tokens=2)


def text(value):
    return NS(stop_reason="end_turn", model="claude-opus-5-5", usage=usage(), content=[NS(type="text", text=value)])


def tool_use(*inputs):
    blocks = [NS(type="tool_use", id=f"t{i}", name="add", input=v) for i, v in enumerate(inputs)]
    return NS(stop_reason="tool_use", model="claude-opus-5-5", usage=usage(), content=blocks)


def stop(reason, **extra):
    return NS(stop_reason=reason, model="claude-opus-5-5", usage=usage(), content=[], **extra)


class Stub:
    def __init__(self, *messages):
        self.messages, self.requests = list(messages), []
        self.beta = NS(messages=NS(stream=self.stream))

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        message = self.messages.pop(0)

        class Context:
            def __enter__(self):
                return NS(get_final_message=lambda: message)

            def __exit__(self, *a):
                return False

        return Context()


def call(stub, config=None, budget=None, tools=(TOOL,)):
    config = config or Config()
    return llm.AnthropicLLM(config, client=stub).run(
        agent="flight", call="propose", system="s", user="{}", output_model=Answer, tools=list(tools),
        validate=None, budget=budget or llm.RunBudget.from_config(config))


def test_tool_loop():
    stub = Stub(tool_use({"x": 1}, {"x": 2}), text('{"value": 3}'))
    result = call(stub)
    assert result.output.value == 3 and result.usage.calls == 2 and result.usage.input_tokens == 24
    results = stub.requests[1]["messages"][-1]["content"]
    assert [r["content"] for r in results] == ['{"y": 2}', '{"y": 3}']


def test_request_shape():
    stub = Stub(text('{"value": 1}'))
    call(stub)
    request = stub.requests[0]
    assert request["thinking"] == {"type": "adaptive"} and request["output_config"]["effort"] == "medium"
    assert request["tools"][0]["strict"] and "tool_choice" not in request
    assert not {"temperature", "top_p", "top_k"} & set(request)
    assert request["fallbacks"] == "default" and request["betas"] == [llm.FALLBACK_BETA]
    stub = Stub(text('{"value": 1}'))
    call(stub, Config.model_validate({"api": {"fallbacks": "off"}}))
    assert "fallbacks" not in stub.requests[0] and "betas" not in stub.requests[0]


def test_one_repair_then_error():
    stub = Stub(text("nope"), text('{"value": 1}'))
    assert call(stub).output.value == 1 and len(stub.requests) == 2
    with pytest.raises(llm.AgentOutputError):
        call(Stub(text("nope"), text("still nope")))


def test_refusal():
    with pytest.raises(llm.AgentRefusalError) as error:
        call(Stub(stop("refusal", stop_details=NS(category="cyber"))))
    assert error.value.category == "cyber"


def test_max_tokens_retries_once():
    stub = Stub(stop("max_tokens"), text('{"value": 1}'))
    call(stub)
    assert [r["max_tokens"] for r in stub.requests] == [32000, 64000]
    with pytest.raises(llm.AgentOutputError):
        call(Stub(stop("max_tokens"), stop("max_tokens")))


def test_tool_budget_and_invalid_input():
    config = Config.model_validate({"limits": {"max_tool_iterations": 1}})
    stub = Stub(tool_use({"x": "a"}), tool_use({"x": 1}), text('{"value": 1}'))
    call(stub, config)
    first = stub.requests[1]["messages"][-1]["content"][0]
    assert first["is_error"] and first["content"].startswith("INVALID_INPUT")
    assert stub.requests[2]["tool_choice"] == {"type": "none"}


def test_budget_stops_before_a_request():
    stub = Stub()
    with pytest.raises(llm.CostLimitReached):
        call(stub, budget=llm.RunBudget(max_calls=0, max_cost_usd=1))
    assert stub.requests == []
    assert issubclass(Answer, BaseModel)
