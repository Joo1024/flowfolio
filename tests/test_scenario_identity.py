from dataclasses import replace

import pytest

from flowfolio import D, EvaluationSpec, Scenario, evaluate, run
from flowfolio.verify import verify


def test_replaced_scenario_cannot_reuse_identity(root):
    case = Scenario.load(root / "cases/hand_fees.json")
    free = replace(case, fees=replace(case.fees, fixed=D(0), rate=D(0)))
    assert free.fingerprint != case.fingerprint
    with pytest.raises((ValueError, TypeError), match="fingerprint.*init=False"):
        replace(free, fingerprint=case.fingerprint)
    strategy = root / "strategies/dca"
    original, changed = run(strategy, case), run(strategy, free)
    assert any(item["path"] == "manifest.scenario.sha256" for item in verify(original, free))
    with pytest.raises(ValueError, match="baseline"):
        evaluate(changed, EvaluationSpec(), baseline=original)


def test_replaced_scenario_snapshots_mutable_inputs(flat_data):
    case = Scenario.from_dict(flat_data)
    flows = list(reversed(case.cashflows))
    execution = dict(case.execution)
    clone = replace(case, cashflows=flows, execution=execution, expected_metrics={})
    flows.clear()
    execution["slippage"] = "1"
    assert clone == case
    assert clone.fingerprint == case.fingerprint


def test_json_order_cannot_break_a_price_tie(flat_data, make_package, engine):
    strategy = make_package("""
assert tuple(c.account.positions) == tuple(c.market.prices) == ("BOND", "EQUITY")
best = max(c.market.prices, key=c.market.prices.get)
return StrategyDecision((OrderIntent(best, "buy", c.contribution, "tie", "pick"),))
""".strip())
    first = Scenario.from_dict(flat_data)
    for bar in flat_data["bars"]:
        for field in ("open", "close"):
            bar[field] = dict(reversed(bar[field].items()))
    second = Scenario.from_dict(flat_data)
    assert first.fingerprint == second.fingerprint
    assert run(strategy, first, engine).to_json() == run(strategy, second, engine).to_json()
