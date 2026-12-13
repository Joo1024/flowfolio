import pytest

from flowfolio import D, Fill, Run, Scenario, StrategyPackage
from flowfolio.engines.reference import ReferenceExecutionEngine


@pytest.mark.parametrize("change", ["zero", "missing", "extra", "one_lot", "cash"])
def test_bad_opening_snapshot_never_reaches_strategy(root, make_package, change):
    class BadSnapshot(ReferenceExecutionEngine):
        def execute(self, run):
            account = run.scenario.initial_account
            positions = dict(account.positions)
            cash = account.cash
            run.initial(cash, positions, D(1700))
            cash += run.flow(1)
            if change == "zero":
                positions["EQUITY"] = D(0)
            elif change == "missing":
                del positions["BOND"]
            elif change == "extra":
                positions["EXTRA"] = D(0)
            elif change == "one_lot":
                positions["BOND"] += D("0.00000001")
            else:
                cash -= D(1)
            run.open(1, cash, positions)

    strategy = StrategyPackage.load(make_package('raise AssertionError("invalid decision input")'))
    case = Scenario.load(root / "cases/allocation_cycle.json")
    with pytest.raises(RuntimeError, match="opening cash" if change == "cash" else "opening positions"):
        Run(case, strategy, {}, BadSnapshot()).execute()


def test_holdings_are_checked_against_latest_close(root):
    class StaleSnapshot(ReferenceExecutionEngine):
        def execute(self, run):
            empty = {"EQUITY": D(0), "BOND": D(0)}
            run.initial(D(0), empty, D(0))
            order, = run.open(1, run.flow(1), empty)
            run.record_fill(Fill(order.intent_id, order.quantity, order.price, order.fee))
            run.close(D(0), {**empty, "EQUITY": D(10)}, D(100))
            run.open(2, run.flow(2), empty)

    strategy = StrategyPackage.load(root / "strategies/dca")
    case = Scenario.load(root / "cases/flat.json")
    with pytest.raises(RuntimeError, match="opening positions"):
        Run(case, strategy, {}, StaleSnapshot()).execute()
