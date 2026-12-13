import pytest

from flowfolio import D, EvaluationSpec, Scenario, evaluate, run
from flowfolio.engines.reference import ReferenceExecutionEngine
from flowfolio.verify import verify


@pytest.fixture
def weekly_data(one_period):
    for day in ("2024-02-08", "2024-02-09", "2024-02-15"):
        one_period["bars"].append({**one_period["bars"][-1], "date": day})
    # Intentionally unordered to exercise preflight and chronological execution.
    one_period["cashflows"].extend([
        {"date": "2024-02-15", "amount": "150"},
        {"date": "2024-02-08", "amount": "50"},
    ])
    return one_period


def test_intra_month_contributions_are_invested_and_valued_once(root, weekly_data, engine):
    scenario = Scenario.from_dict(weekly_data)
    result = run(root / "strategies/dca", scenario, engine)
    assert result.manifest["status"] == "completed", result.diagnostics
    assert verify(result, scenario) == []
    expected = [("2024-02-01", D(100)), ("2024-02-08", D(50)), ("2024-02-15", D(150))]
    assert [(row["date"], row["amount"]) for row in result.cashflows] == expected
    assert [(row["date"], row["requested"]) for row in result.fills] == expected
    assert [row["external_flow"] for row in result.valuations] == [0, 100, 50, 0, 150]
    assert [row["equity"] for row in result.valuations] == [0, 100, 150, 150, 300]
    metrics = evaluate(result, EvaluationSpec()).metrics
    assert metrics["contributions"] == 300
    assert metrics["time_weighted_return"] == 0


class MonthlyEngine(ReferenceExecutionEngine):
    capabilities = ReferenceExecutionEngine.capabilities - {"intra_month_contributions"}


def test_intra_month_requirement_checked_before_strategy_import(make_package, weekly_data):
    package = make_package("return StrategyDecision()")
    (package / "strategy.py").write_text("raise AssertionError('unexpected import')\n")
    result = run(package, Scenario.from_dict(weekly_data), MonthlyEngine())
    assert result.manifest["status"] == "unsupported"
    assert "intra_month_contributions" in result.diagnostics[0]["message"]


def test_monthly_engine_can_handle_same_month_in_different_years(root, one_period):
    one_period["bars"].append({**one_period["bars"][-1], "date": "2025-02-01"})
    one_period["cashflows"].append({"date": "2025-02-01", "amount": "100"})
    result = run(root / "strategies/dca", Scenario.from_dict(one_period), MonthlyEngine())
    assert result.manifest["status"] == "completed", result.diagnostics
    assert result.valuations[-1]["equity"] == 200


@pytest.mark.parametrize("day", ["2024-01-01", "2024-02-02"])
def test_contributions_require_an_execution_date(one_period, day):
    one_period["cashflows"][0]["date"] = day
    with pytest.raises(ValueError, match="execution date"):
        Scenario.from_dict(one_period)
