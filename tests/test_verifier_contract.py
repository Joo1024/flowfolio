"""Use the same protocol examples to constrain execution and independent replay."""
import pytest

from flowfolio import D, RunResult, Scenario, protocol, run
from flowfolio.contract import Rejection
from flowfolio.verify import verify


# Literal wire codes ensure a simultaneous rename on both paths still breaks a test.
REJECTIONS = [
    ('OrderIntent("EQUITY", "buy", D(0), "", "rule")', "missing_provenance"),
    ('OrderIntent("UNKNOWN", "buy", D(0), "buy", "rule")', "nonpositive_amount"),
    ('TransferIntent("invest", "invest", D(1), "save", "rule")', "invalid_budget_transfer"),
    ('TransferIntent("invest", "reserve", D(101), "save", "rule")', "insufficient_budget"),
    ('OrderIntent("EQUITY", "buy", D(101), "buy", "rule")', "insufficient_budget"),
    ('OrderIntent("UNKNOWN", "buy", D(50), "buy", "rule")', "unknown_symbol"),
    ('OrderIntent("EQUITY", "buy", D(50), "buy", "rule", "other")', "unknown_budget"),
    ('OrderIntent("EQUITY", "buy", D(11), "buy", "rule")', "budget_below_minimum_fill"),
    ('OrderIntent("EQUITY", "short", D(1), "sell", "rule")', "invalid_side"),
    ('OrderIntent("EQUITY", "sell", D(2), "sell", "rule")', "oversell"),
    ('OrderIntent("EQUITY", "sell", D("1e-9"), "sell", "rule")', "quantity_below_lot"),
    ('OrderIntent("EQUITY", "sell", D(1), "sell", "rule")', "fee_exceeds_proceeds"),
]


def test_cases_cover_all_protocol_rejections():
    assert {code for _, code in REJECTIONS} == set(Rejection)


@pytest.mark.parametrize("action,expected", REJECTIONS)
def test_rejection_contract(make_package, one_period, tmp_path, monkeypatch, action, expected):
    one_period["initial_positions"] = {"EQUITY": "1"}
    one_period["fees"]["fixed"] = "11"
    one_period["execution"]["insufficient_cash"] = "reject"
    scenario = Scenario.from_dict(one_period)
    package = make_package(f"return StrategyDecision(({action},))")
    result = run(package, scenario)
    assert result.manifest["status"] == "completed", result.diagnostics
    result.write(tmp_path / "ledger")
    saved = RunResult.load(tmp_path / "ledger")
    feedback, = saved.fills + saved.transfers
    assert (feedback["status"], feedback["rejection"]) == ("rejected", expected)

    def forbidden(*args, **kwargs):
        pytest.fail("verification must not regenerate the order")

    monkeypatch.setattr(protocol, "prepare_request", forbidden)
    monkeypatch.setattr(protocol, "affordable_quantity", forbidden)
    assert verify(saved, scenario) == []
    feedback["rejection"] = "wrong_code"
    assert any(f["layer"] == "execution" for f in verify(saved, scenario))


def test_independent_replay_detects_bad_sizing(root, one_period, monkeypatch):
    # 100 at a price of 10 buys 10 shares. A consistent 9-share ledger still fails.
    monkeypatch.setattr(protocol, "affordable_quantity", lambda *args, **kwargs: D(9))
    result = run(root / "strategies/dca", Scenario.from_dict(one_period))
    assert result.fills[0]["quantity"] == 9
    assert result.manifest["status"] == "invalid"
    assert [f["message"] for f in result.diagnostics] == ["buy did not execute maximum affordable lot"]
