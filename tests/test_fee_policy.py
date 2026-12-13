"""Context-aware and minimum fees across the complete execution path."""
from dataclasses import dataclass
from decimal import Decimal
import json
import pytest

from flowfolio import D, ExecutionQuote, MinimumFeeModel, RunResult, Scenario, quote_fee, run
from flowfolio.engines.reference import ReferenceExecutionEngine
from flowfolio.protocol import affordable_quantity
from flowfolio.verify import verify


@dataclass(frozen=True)
class ExchangeFee:
    policy: str
    charge: Decimal
    monotone_buy_cost = True

    def raw_fee(self, order: ExecutionQuote):
        if order.side == "sell":
            return 2 * self.charge
        return self.charge if order.symbol == "EQUITY" else D(0)


def test_context_fee(make_package, one_period, engine, tmp_path):
    strategy = make_package('''return StrategyDecision((
    OrderIntent("EQUITY", "sell", D(1), "reduce", "sell"),
    OrderIntent("BOND", "buy", D(50), "allocate", "bond"),
    OrderIntent("EQUITY", "buy", D(50), "allocate", "equity"),
))''')
    one_period["fees"] = {"policy": "exchange-v1", "charge": "1.005"}
    one_period["initial_positions"] = {"EQUITY": "1"}
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(one_period))
    factories = {"exchange-v1": lambda c: ExchangeFee(c["policy"], D(c["charge"]))}
    scenario = Scenario.load(path, fee_policies=factories)
    result = run(strategy, scenario, engine)
    assert result.manifest["status"] == "completed", result.diagnostics
    assert result.manifest["fees"] == one_period["fees"]
    assert [(row["quantity"], row["fee"]) for row in result.fills] == [
        (D(1), D("2.01")), (D(5), D(0)), (D("4.899"), D("1.01")),
    ]
    assert result.valuations[-1]["cash"] == D("7.99")
    result.write(tmp_path / "result")
    saved = RunResult.load(tmp_path / "result")
    assert not verify(saved, scenario)
    saved.fills[0]["fee"] = D("1.01")
    assert any(x["path"].endswith(".fee") for x in verify(saved, scenario))
    one_period["fees"]["charge"] = "1.006"
    assert Scenario.from_dict(one_period, fee_policies=factories).fingerprint != scenario.fingerprint


@pytest.mark.parametrize("minimum,quantity,fee", [("2.005", "9.799", "2.01"), ("100", "0", "0")])
def test_minimum_fee(root, one_period, engine, minimum, quantity, fee):
    one_period["fees"] = {"fixed": "0.5", "rate": "0.01", "minimum": minimum}
    scenario = Scenario.from_dict(one_period)
    result = run(root / "strategies/dca", scenario, engine)
    assert result.manifest["status"] == "completed"
    assert result.manifest["fees"] == one_period["fees"]
    assert result.fills[0]["quantity"] == D(quantity)
    assert result.fills[0]["fee"] == D(fee)
    assert scenario.fees.calculate(D(0), D(10)) == 0
    assert scenario.fees.calculate(D(1000), D(10)) == D("100.50")


def test_fee_policy_capability(root, one_period):
    class LegacyEngine(ReferenceExecutionEngine):
        capabilities = ReferenceExecutionEngine.capabilities - {"fee_policy"}

    legacy = run(root / "strategies/dca", Scenario.from_dict(one_period), LegacyEngine())
    assert legacy.manifest["status"] == "completed"
    assert legacy.manifest["fees"] == one_period["fees"]
    one_period["fees"]["minimum"] = "1"
    scenario = Scenario.from_dict(one_period)
    assert isinstance(scenario.fees, MinimumFeeModel)
    result = run(root / "strategies/dca", scenario, LegacyEngine())
    assert result.manifest["status"] == "unsupported"
    assert "fee_policy" in result.diagnostics[0]["message"]
    one_period["fees"]["minimum"] = "-1"
    with pytest.raises(ValueError):
        Scenario.from_dict(one_period)


def test_unregistered_or_ambiguous_policy(one_period):
    one_period["fees"] = {"policy": "exchange-v1", "charge": "1"}
    with pytest.raises(ValueError, match="unknown fee policy"):
        Scenario.from_dict(one_period)
    with pytest.raises(ValueError, match="configuration"):
        Scenario.from_dict(one_period, fee_policies={"exchange-v1": lambda c: ExchangeFee(c["policy"], D(2))})


def test_nonmonotone_policy(one_period):
    class Rebate(ExchangeFee):
        monotone_buy_cost = False

    one_period["fees"] = {"policy": "rebate", "charge": "1"}
    policy = Rebate("rebate", D(1))
    with pytest.raises(ValueError, match="monotone"):
        Scenario.from_dict(one_period, fee_policies={"rebate": lambda c: policy})
    with pytest.raises(ValueError, match="monotone"):
        affordable_quantity(D(10), D(1), policy, symbol="EQUITY")


@pytest.mark.parametrize("amount", [Decimal("-0.001"), Decimal("NaN"), Decimal("Infinity"), 0.5])
def test_invalid_fee_rejected(amount):
    with pytest.raises(ValueError, match="nonnegative Decimal"):
        quote_fee(ExchangeFee("exchange-v1", amount), "EQUITY", "buy", D(1), D(5))
