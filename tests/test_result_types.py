"""RunResult keeps the same Python financial types across the wire boundary."""
from decimal import Decimal
import json

import pytest

from flowfolio import D, RunResult, Scenario, run
from flowfolio.verify import verify


@pytest.mark.parametrize("strategy", ["dca", "reserve_drawdown", "threshold_rebalance"])
def test_execution_and_loaded_ledgers_match(root, engine, strategy, tmp_path):
    case = Scenario.load(root / "cases/allocation_cycle.json")
    result = run(root / "strategies" / strategy, case, engine)
    result.write(tmp_path / "run")
    loaded = RunResult.load(tmp_path / "run")
    assert loaded == result
    assert loaded.to_json() == result.to_json()
    assert verify(loaded, case) == []
    for row in loaded.cashflows + loaded.intents + loaded.transfers:
        assert isinstance(row["amount"], Decimal)
    for row in loaded.fills:
        for field in ("requested", "quantity", "notional", "fee", "cash_delta", "residual"):
            assert isinstance(row[field], Decimal)
        assert row["price"] is None or isinstance(row["price"], Decimal)
    for row in loaded.valuations:
        for field in ("cash", "equity", "external_flow"):
            assert isinstance(row[field], Decimal)
        for field in ("positions", "budgets"):
            assert all(isinstance(n, Decimal) for n in row[field].values())


def test_only_financial_columns_are_converted(make_package, one_period, tmp_path):
    package = make_package(
        'return StrategyDecision((TransferIntent("invest", "reserve", D("2.50"), "save", "001"), '
        'OrderIntent("UNKNOWN", "buy", D("1.50"), "buy", "002")), '
        '{"amount": "0001", "nested": [{"quantity": "001.20"}]})',
        parameters={"symbol": {"type": "string", "default": "001", "description": "Symbol"}},
    )
    result = run(package, Scenario.from_dict(one_period))
    result.write(tmp_path / "run")
    assert json.loads((tmp_path / "run/transfers.json").read_text())[0]["amount"] == "2.50"
    loaded = RunResult.load(tmp_path / "run")
    assert loaded == result
    assert loaded.manifest["parameters"]["symbol"] == "001"
    assert loaded.decisions[0]["state"] == {"amount": "0001", "nested": [{"quantity": "001.20"}]}
    assert loaded.transfers[0]["rule_id"] == "001"
    assert loaded.fills[0]["price"] is None
    assert loaded.fills[0]["residual"] + loaded.transfers[0]["amount"] == D(4)


def test_snapshot_is_detached_and_recursively_read_only(root):
    result = run(root / "strategies/dca", root / "cases/flat.json")
    snapshot = result.snapshot()
    result.valuations[-1]["positions"]["EQUITY"] = D(0)
    assert snapshot["valuations"][-1]["positions"]["EQUITY"] == D(30)
    with pytest.raises(TypeError):
        snapshot["valuations"][-1]["positions"]["EQUITY"] = D(0)
    with pytest.raises(TypeError):
        snapshot["decisions"][0]["intent_ids"][0] = "altered"


def test_corrupt_decimal_remains_available_to_verifier(root, tmp_path):
    scenario = Scenario.load(root / "cases/hand_fees.json")
    result = run(root / "strategies/dca", scenario)
    result.fills[0]["price"] = "corrupt"
    result.write(tmp_path / "run")
    saved = RunResult.load(tmp_path / "run")
    assert saved.fills[0]["price"] == "corrupt"
    assert verify(saved, scenario)[0]["layer"] == "schema"


def test_transfer_feedback_can_be_used_for_arithmetic(make_package, flat_data):
    package = make_package("""
if not c.feedback:
    return StrategyDecision((TransferIntent("invest", "reserve", D("2.50"), "save", "rule"),))
assert c.feedback[0]["amount"] + D("1.50") == D(4)
return StrategyDecision()
""".strip())
    result = run(package, Scenario.from_dict(flat_data))
    assert result.manifest["status"] == "completed"
