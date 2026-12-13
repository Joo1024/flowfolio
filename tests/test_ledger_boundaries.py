from copy import deepcopy
from decimal import localcontext
from enum import StrEnum
import json

import pytest

from flowfolio import D, Scenario, run
from flowfolio.verify import compare, verify


@pytest.mark.parametrize("section", ["intents", "fills", "transfers"])
def test_verify_checks_ledger_order(root, section):
    case = Scenario.load(root / "cases/allocation_cycle.json")
    result = run(root / "strategies/reserve_drawdown", case)
    getattr(result, section).reverse()
    assert any(f["path"] == section and f["layer"] == "timing" for f in verify(result, case))


def test_verify_checks_same_day_order(make_package, one_period):
    package = make_package("""
return StrategyDecision(tuple(OrderIntent("EQUITY", "buy", D(10), str(i), "test") for i in range(2)))
""".strip())
    case = Scenario.from_dict(one_period)
    result = run(package, case)
    result.fills.reverse()
    assert verify(result, case)[0]["path"] == "fills"


@pytest.mark.parametrize("field", ["positions", "budgets"])
def test_verify_invalid_map_reports_path(root, field):
    case = Scenario.load(root / "cases/hand_fees.json")
    result = run(root / "strategies/dca", case)
    result.valuations[1][field] = list(result.valuations[1][field])
    finding, = verify(result, case)
    assert finding["layer"] == "schema"
    assert finding["path"] == f"valuations[1].{field}"


def test_missing_is_distinct_from_explicit_null(root):
    left = run(root / "strategies/dca", root / "cases/hand_fees.json")
    right = deepcopy(left)
    assert right.fills[0].pop("rejection") is None
    assert compare(left, right) == [
        {"layer": "execution", "path": "fills[0].rejection", "missing": "right"}
    ]


@pytest.mark.parametrize("delta,expected", [("9e-8", True), ("1e-8", False)])
def test_returns_have_their_own_tolerance(root, delta, expected):
    left = run(root / "strategies/dca", root / "cases/hand_fees.json")
    right = deepcopy(left)
    right.valuations[-1]["equity"] += D(delta)
    with localcontext() as ctx:
        ctx.prec = 6
        paths = [d["path"] for d in compare(left, right)]
    assert paths == (["evaluation.time_weighted_return"] if expected else [])


def test_drawdown_checked_even_when_final_return_matches(root, one_period):
    one_period["bars"].append({**one_period["bars"][-1], "date": "2024-02-02"})
    left = run(root / "strategies/dca", Scenario.from_dict(one_period))
    right = deepcopy(left)
    right.valuations[1]["equity"] -= D("9e-8")
    diff, = compare(left, right)
    assert diff["path"] == "evaluation.max_drawdown"


def test_wire_mapping_and_string_enums_match_model(root):
    class Name(StrEnum):
        DCA = "dca"

    case = Scenario.load(root / "cases/flat.json")
    result = run(root / "strategies/dca", case)
    wire = json.loads(result.to_json())
    result.manifest["strategy"]["name"] = Name.DCA
    assert verify(wire, case) == []
    assert compare(result, wire) == []
