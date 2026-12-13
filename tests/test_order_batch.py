"""Exercise batch boundaries through the public execution callbacks."""
import pytest

from flowfolio import D, Fill, Scenario, run
from flowfolio.engines.reference import ReferenceExecutionEngine


def test_mixed_feedback_restores_intent_order_and_does_not_leak(make_package, flat_data):
    package = make_package("""
if c.date == "2024-02-01":
    return StrategyDecision((
        OrderIntent("EQUITY", "buy", D(60), "first", "a"),
        TransferIntent("invest", "reserve", D(10), "save", "b"),
        OrderIntent("BOND", "buy", D(30), "second", "c"),
        OrderIntent("EQUITY", "buy", D(1), "no cash", "d"),
    ))
if c.date == "2024-03-01":
    assert [row["rule_id"] for row in c.feedback] == ["a", "b", "c", "d"]
    assert [row["status"] for row in c.feedback] == ["filled", "transferred", "filled", "rejected"]
    assert c.account.budgets == {"invest": D(100), "reserve": D(10)}
else:
    assert c.feedback == ()
return StrategyDecision()
""".strip())

    class ReverseFills(ReferenceExecutionEngine):
        def execute(self, run):
            cash = D(0)
            positions = {"EQUITY": D(0), "BOND": D(0)}
            run.initial(cash, positions, cash)
            for index, bar in enumerate(run.scenario.bars[1:], 1):
                cash += run.flow(index)
                orders = run.open(index, cash, positions)
                for order in reversed(orders):
                    cash -= order.quantity * order.price + order.fee
                    positions[order.intent.symbol] += order.quantity
                    fill = Fill(order.intent_id, order.quantity, order.price, order.fee)
                    run.record_fill(fill)
                    with pytest.raises(RuntimeError, match="no pending order"):
                        run.record_fill(fill)
                equity = cash + sum(quantity * bar.close[s] for s, quantity in positions.items())
                run.close(cash, positions, equity)

    result = run(package, Scenario.from_dict(flat_data), ReverseFills())
    assert result.manifest["status"] == "completed", result.diagnostics
    assert [fill["rule_id"] for fill in result.fills] == ["a", "c", "d"]
    assert result.valuations[0]["positions"] == {"EQUITY": 0, "BOND": 0}
    assert result.valuations[1]["budgets"] == {"invest": 0, "reserve": 10}


def test_native_rejection_releases_reservation_for_next_batch(make_package, one_period):
    one_period["bars"].append({**one_period["bars"][-1], "date": "2024-03-01"})
    package = make_package("""
if c.feedback:
    assert c.feedback[0]["rejection"] == "native:margin"
    assert c.account.budgets["invest"] == D(100)
return StrategyDecision((OrderIntent("EQUITY", "buy", D(100), "invest", "a"),))
""".strip())

    class RejectFirst(ReferenceExecutionEngine):
        def execute(self, run):
            positions = {"EQUITY": D(0), "BOND": D(0)}
            run.initial(D(0), positions, D(0))
            cash = run.flow(1)
            first, = run.open(1, cash, positions)
            run.native_reject(first.intent_id, "margin")
            run.close(cash, positions, cash)
            second, = run.open(2, cash, positions)
            run.record_fill(Fill(second.intent_id, second.quantity, second.price, second.fee))
            positions["EQUITY"] = second.quantity
            run.close(D(0), positions, cash)

    result = run(package, Scenario.from_dict(one_period), RejectFirst())
    assert result.manifest["status"] == "invalid"
    assert result.diagnostics[0]["path"] == result.fills[0]["intent_id"]
    assert [row["status"] for row in result.fills] == ["rejected", "filled"]
    assert [row["budgets"]["invest"] for row in result.valuations] == [0, 100, 0]
