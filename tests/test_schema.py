from trip_planner import models as m
from trip_planner.data import load_data
from trip_planner.llm import to_strict_schema
from trip_planner.tools import specs

OUTPUTS = [m.IntakeOutput, m.FlightProposal, m.StayProposal, m.ActivityProposal, m.CritiqueOutput,
           m.FlightCounter, m.StayCounter, m.ActivityCounter]
DROPPED = {"title", "default", "minimum", "maximum", "pattern", "minLength", "maxLength", "maxItems"}


def tool_models():
    data = load_data("data/mock")
    return {name: [t.input_model for t in getattr(specs, f"{name}_tools")(data)]
            for name in ("intake", "flight", "stay", "activity")}


def walk(node, path=()):
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from walk(value, path + (key,))
    elif isinstance(node, list):
        for value in node:
            yield from walk(value, path)


def test_strict_schemas():
    for model in OUTPUTS + [x for group in tool_models().values() for x in group]:
        for path, node in walk(to_strict_schema(model)):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False, (model, path)
                assert node["required"] == list(node.get("properties", {}))
            if not (path and path[-1] in ("properties", "$defs")):
                assert not DROPPED & set(node), (model, path)


def unions(schema):
    """Nullable parameters, counting each use of a shared definition."""
    defs = schema.get("$defs", {})

    def count(node):
        if isinstance(node, list):
            return sum(map(count, node))
        if not isinstance(node, dict):
            return 0
        if "$ref" in node:
            return count(defs[node["$ref"].split("/")[-1]])
        return ("anyOf" in node) + sum(count(v) for k, v in node.items() if k != "$defs")

    return count(schema)


def test_union_limit_per_request():
    groups = tool_models()
    for agent, outputs in {"intake": [m.IntakeOutput], "flight": [m.FlightCounter, m.CritiqueOutput],
                           "stay": [m.StayCounter, m.CritiqueOutput],
                           "activity": [m.ActivityCounter, m.CritiqueOutput]}.items():
        tools = sum(unions(to_strict_schema(x)) for x in groups[agent])
        assert len(groups[agent]) <= 20
        for output in outputs:
            assert unions(to_strict_schema(output)) + tools <= 16, (agent, output)
