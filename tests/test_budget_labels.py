from copy import deepcopy

import pytest

from flowfolio import D, Scenario, run
from flowfolio.verify import verify


def test_custom_budget_lifecycle(one_period, make_package, engine):
    one_period.update(initial_cash="40", initial_budgets={"core": "10", "flex": "20", "rainy": "10"},
                      contribution_budget="core")
    case = Scenario.from_dict(one_period)
    strategy = make_package("""
assert c.contribution_budget == "core"
assert c.account.budgets == {"core": D(110), "flex": D(20), "rainy": D(10)}
return StrategyDecision((
    TransferIntent("core", "flex", D(10), "save", "save"),
    OrderIntent("EQUITY", "buy", D(100), "base", "base"),
    OrderIntent("BOND", "buy", D(40), "clip", "clip", budget="flex"),
    OrderIntent("BOND", "buy", D(1), "missing", "missing", budget="invest"),
))
""".strip())
    result = run(strategy, case, engine)
    assert result.manifest["status"] == "completed", result.diagnostics
    assert [x["budget"] for x in result.fills] == ["core", "flex", "invest"]
    assert [x["status"] for x in result.fills] == ["filled", "partial", "rejected"]
    assert result.fills[-1]["rejection"] == "unknown_budget"
    assert result.valuations[-1]["budgets"] == {"core": 0, "flex": 0, "rainy": 10}
    changed = deepcopy(result)
    changed.valuations[-1]["budgets"].update(core=D(1), rainy=D(9))
    assert any(x["path"].endswith("budgets.core") for x in verify(changed, case))


@pytest.mark.parametrize("strategy", ["dca", "threshold_rebalance", "reserve_drawdown"])
def test_example_strategies_use_configured_contribution_budget(root, one_period, strategy):
    one_period.update(initial_budgets={"main": "0", "reserve": "0"}, contribution_budget="main")
    result = run(root / "strategies" / strategy, Scenario.from_dict(one_period))
    assert result.manifest["status"] == "completed"
    assert result.fills and all(x["budget"] == "main" for x in result.fills)


@pytest.mark.parametrize("budgets,target", [
    ({}, "invest"), ([], "invest"), ({" ": "0"}, " "), ({"a": "0"}, "missing"),
    ({"a": "0.00000001"}, "a"), ({"a": "-1", "b": "1"}, "a"), ({"a": 0}, "a"),
])
def test_invalid_budget_configuration(one_period, budgets, target):
    one_period.update(initial_budgets=budgets, contribution_budget=target)
    with pytest.raises(ValueError):
        Scenario.from_dict(one_period)


@pytest.mark.parametrize("labels,target", [({"core": "0"}, "core"), ({"reserve": "0"}, "reserve")])
def test_separate_reserve_is_checked_before_execution(root, one_period, labels, target):
    one_period.update(initial_budgets=labels, contribution_budget=target)
    result = run(root / "strategies/reserve_drawdown", Scenario.from_dict(one_period))
    assert result.manifest["status"] == "unsupported"
    assert not result.valuations
    assert "separate budget: reserve" in result.diagnostics[0]["message"]
