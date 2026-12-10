from conftest import load_brief
from helpers import plan

from trip_planner.agents.budget import budget_objections
from test_constraints import evaluate


def test_objections_by_savings(data):
    brief = load_brief("infeasible")
    pool = [evaluate(data, brief, activities=plan()), evaluate(data, brief, stay="ST-LIS-CHI1")]
    found, shortfall = budget_objections(brief, data, pool, 1, 1)
    savings = [o.evidence["potential_savings_cents"] for o in found]
    assert shortfall and savings == sorted(savings, reverse=True) and len(found) == 3
    assert all(o.evidence["overage_cents"] == pool[0].cost.total_cents - 90000 for o in found)
    assert [o.id for o in found] == ["o1-1", "o1-2", "o1-3"] and all(o.severity == "hard" for o in found)


def test_no_objections_within_budget(data, brief):
    assert budget_objections(brief, data, [evaluate(data)], 1, 1) == ([], False)
    assert load_brief().budget_cents == 600000
