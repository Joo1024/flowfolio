"""Independent ledger reconstruction and cross-engine diagnostics."""
from decimal import InvalidOperation, ROUND_FLOOR, Context as DecimalContext, localcontext
from .contract import CashPolicy, Rejection
from .evaluation import EvaluationSpec, evaluate
from .model import (
    ActionResponse, D, LOT, OrderResponse, RETURN_TOLERANCE, TOLERANCE, TransferResponse,
    ZERO, plain,
)


def verify(result, scenario):
    with localcontext(DecimalContext(prec=40)):
        try:
            return _verify(result, scenario)
        except (KeyError, TypeError, ValueError, ArithmeticError) as error:
            return [{"layer": "schema", "path": "result", "message": f"{type(error).__name__}: {error}"}]


def _intent_error(intent, available, sellable, prices, fees, policy) -> Rejection | None:
    """Validate against the pre-execution reservations, independently of prepare.

    This is not a fill generator: the ledger below must still prove actual
    quantities, fee quotations, maximal affordability and account conservation.
    """
    amount = D(intent["amount"])
    error = Rejection.MISSING_PROVENANCE if not intent["reason"] or not intent["rule_id"] else None
    if amount <= 0:
        error = error or Rejection.NONPOSITIVE_AMOUNT
    if intent["kind"] == "transfer":
        source, target = intent["source"], intent["target"]
        if source not in available or target not in available or source == target:
            return error or Rejection.INVALID_BUDGET_TRANSFER
        return error or (Rejection.INSUFFICIENT_BUDGET if amount > available[source] else None)
    symbol, budget, side = intent["symbol"], intent["budget"], intent["side"]
    if symbol not in prices:
        error = error or Rejection.UNKNOWN_SYMBOL
    if budget not in available:
        error = error or Rejection.UNKNOWN_BUDGET
    if error:
        return error
    price = prices[symbol]
    if side == "buy":
        if policy == CashPolicy.REJECT and amount > available[budget]:
            return Rejection.INSUFFICIENT_BUDGET
        if min(amount, available[budget]) < LOT * price + fees.calculate(LOT, price):
            return Rejection.BUDGET_BELOW_MINIMUM_FILL
    elif side == "sell":
        if amount > sellable[symbol]:
            return Rejection.OVERSELL
        quantity = (amount / LOT).to_integral_value(rounding=ROUND_FLOOR) * LOT
        if quantity == 0:
            return Rejection.QUANTITY_BELOW_LOT
        if quantity * price < fees.calculate(quantity, price):
            return Rejection.FEE_EXCEEDS_PROCEEDS
    else:
        return Rejection.INVALID_SIDE
    return None


def _validate_execution_engine(manifest):
    execution_engine = manifest["execution_engine"]
    if not all(isinstance(execution_engine[field], str) and execution_engine[field]
               for field in ("name", "version")):
        raise ValueError("manifest.execution_engine requires a name and version")


def _check_number(findings, path, actual, expected, tolerance=TOLERANCE, layer="accounting"):
    if abs(D(actual) - D(expected)) > tolerance:
        findings.append({"layer": layer, "path": path, "actual": str(actual), "expected": str(expected)})


def _check_timing(r, scenario, findings):
    fill_map = {f["intent_id"]: f for f in r["fills"]}
    transfer_map = {f["intent_id"]: f for f in r["transfers"]}
    intents_by_date = {bar.date: [] for bar in scenario.bars[1:]}
    for intent in r["intents"]:
        if intent["date"] in intents_by_date:
            intents_by_date[intent["date"]].append(intent)
    if [decision["date"] for decision in r["decisions"]] != list(intents_by_date):
        findings.append({"layer": "timing", "path": "decisions", "message": "decision dates do not match execution dates"})
    for index, decision in enumerate(r["decisions"]):
        expected_ids = [intent["intent_id"] for intent in intents_by_date.get(decision["date"], ())]
        if decision["intent_ids"] != expected_ids:
            findings.append({"layer": "timing", "path": f"decisions[{index}].intent_ids",
                             "message": "decision does not match its ordered intents"})
        if not isinstance(decision["state"], dict):
            findings.append({"layer": "schema", "path": f"decisions[{index}].state",
                             "message": "decision state must be an object"})
    for section in ("intents", "fills", "transfers"):
        ids = [x["intent_id"] for x in r[section]]
        if len(ids) != len(set(ids)):
            findings.append({"layer": "execution", "path": section, "message": "duplicate intent_id"})
        if any(x["date"] not in intents_by_date for x in r[section]):
            findings.append({"layer": "timing", "path": section, "message": "action outside execution dates"})
    if set(fill_map) | set(transfer_map) != {x["intent_id"] for x in r["intents"]} or set(fill_map) & set(transfer_map):
        findings.append({"layer": "execution", "path": "feedback", "message": "feedback/intent identity mismatch"})
    expected_flows = [{"date": flow.date, "amount": flow.amount, "currency": scenario.currency}
                      for flow in sorted(scenario.cashflows, key=lambda x: x.date) if flow.amount]
    if len(r["cashflows"]) != len(expected_flows):
        findings.append({"layer": "timing", "path": "cashflows", "message": "cashflow count mismatch"})
    for actual, expected in zip(r["cashflows"], expected_flows):
        if actual["date"] != expected["date"] or actual["currency"] != expected["currency"]:
            findings.append({"layer": "timing", "path": "cashflows", "message": "cashflow date/currency mismatch"})
        _check_number(findings, "cashflows.amount", actual["amount"], expected["amount"], ZERO)
    if len(r["valuations"]) != len(scenario.bars):
        findings.append({"layer": "timing", "path": "valuations", "message": "valuation count mismatch"})
    return intents_by_date, fill_map, transfer_map, expected_flows


def _bind_feedback(intent, fill_map, transfer_map, findings) -> ActionResponse | None:
    """Only replay feedback bound to the original action and its exact amount."""
    key = intent["intent_id"]
    if intent["kind"] not in {"order", "transfer"}:
        findings.append({"layer": "execution", "path": key + ".kind", "message": "unknown intent kind"})
        return None
    f = (fill_map if intent["kind"] == "order" else transfer_map).get(key)
    if f is None:
        findings.append({"layer": "execution", "path": key, "message": "missing feedback of the required kind"})
        return None
    before_binding = len(findings)
    binding_fields = ("date", "reason", "rule_id") + (
        ("symbol", "side", "budget") if intent["kind"] == "order" else ("kind", "source", "target"))
    for field in binding_fields:
        if f[field] != intent[field]:
            findings.append({"layer": "execution", "path": f"{key}.{field}", "actual": f[field], "expected": intent[field]})
    amount_field = "requested" if intent["kind"] == "order" else "amount"
    _check_number(findings, f"{key}.{amount_field}", f[amount_field], intent["amount"], ZERO, "execution")
    return f if len(findings) == before_binding else None


def _replay_transfer(intent, f: TransferResponse, error, budgets, available, findings):
    key = intent["intent_id"]
    expected_status = "rejected" if error else "transferred"
    if f["status"] != expected_status or f["rejection"] != error:
        findings.append({"layer": "execution", "path": key + ".status",
                         "actual": f["status"], "expected": expected_status,
                         "message": f"expected rejection: {error}"})
        return
    if f["status"] == "transferred":
        amount = D(intent["amount"])
        for balances in (budgets, available):
            balances[intent["source"]] -= amount
            balances[intent["target"]] += amount


def _check_rejection(intent, f: OrderResponse, error, findings):
    key = intent["intent_id"]
    for field in ("quantity", "fee", "notional", "cash_delta"):
        _check_number(findings, key + "." + field, f[field], ZERO, ZERO, "execution")
    _check_number(findings, key + ".residual", f["residual"], intent["amount"], ZERO, "execution")
    if f["price"] is not None:
        findings.append({"layer": "execution", "path": key + ".price", "message": "rejected order must not have a fill price"})
    if error is None:
        findings.append({"layer": "execution", "path": key, "message": "rejected an executable intent"})
    elif f["rejection"] != error:
        findings.append({"layer": "execution", "path": key + ".rejection", "actual": f["rejection"], "expected": error})


def _check_fill(intent, f: OrderResponse, bar, scenario, available, sellable, findings):
    """Check observed execution and reserve only cash or shares held before this batch."""
    key = intent["intent_id"]
    quantity, fee, notional = D(f["quantity"]), D(f["fee"]), D(f["notional"])
    symbol, budget, side = intent["symbol"], intent["budget"], intent["side"]
    price = bar.open[symbol]
    _check_number(findings, key + ".price", f["price"], price, ZERO, "execution")
    _check_number(findings, key + ".notional", notional, quantity * price, ZERO, "execution")
    _check_number(findings, key + ".fee", fee, scenario.fees.calculate(quantity, price), ZERO, "execution")
    if quantity <= 0 or quantity % LOT != 0:
        findings.append({"layer": "execution", "path": key, "message": "invalid fill lot"})
    if side == "buy":
        limit = min(D(intent["amount"]), available[budget])
        if quantity * price + fee > limit:
            findings.append({"layer": "execution", "path": key, "message": "fill exceeds unreserved budget"})
        if (quantity + LOT) * price + scenario.fees.calculate(quantity + LOT, price) <= limit:
            findings.append({"layer": "execution", "path": key, "message": "buy did not execute maximum affordable lot"})
        expected_status = "partial" if D(intent["amount"]) > available[budget] else "filled"
        available[budget] -= quantity * price + fee
        residual = D(intent["amount"]) - quantity * price - fee
    else:
        expected_quantity = (D(intent["amount"]) / LOT).to_integral_value(rounding=ROUND_FLOOR) * LOT
        _check_number(findings, key + ".quantity", quantity, expected_quantity, ZERO, "execution")
        if quantity > sellable[symbol] + TOLERANCE:
            findings.append({"layer": "execution", "path": key, "message": "fill exceeds unreserved holdings"})
        sellable[symbol] -= quantity
        expected_status = "filled"
        residual = D(intent["amount"]) - quantity
    if f["status"] != expected_status:
        findings.append({"layer": "execution", "path": key + ".status", "actual": f["status"], "expected": expected_status})
    _check_number(findings, key + ".residual", f["residual"], residual)
    signed = quantity if side == "buy" else -quantity
    delta = -signed * price - fee
    _check_number(findings, key + ".cash_delta", f["cash_delta"], delta)
    if side == "buy" and -delta > D(intent["amount"]):
        findings.append({"layer": "execution", "path": key, "message": "buy exceeded intent budget"})
    return signed, delta


def _check_account(index, bar, value, flow, cash, holdings, budgets, findings):
    equity = cash + sum((holdings[s] * bar.close[s] for s in holdings), ZERO)
    for field, expected in (("cash", cash), ("equity", equity), ("external_flow", flow)):
        _check_number(findings, f"valuations[{index}].{field}", value[field], expected)
    for section, expected in (("positions", holdings), ("budgets", budgets)):
        if set(value[section]) != set(expected):
            findings.append({"layer": "accounting", "path": section, "message": "account keys mismatch"})
        for key, amount in expected.items():
            _check_number(findings, f"valuations[{index}].{section}.{key}", value[section].get(key, "0"), amount)
            if amount < 0:
                findings.append({"layer": "accounting", "path": section + "." + key, "message": "negative balance"})
    budget_sum = sum((D(x) for x in value["budgets"].values()), ZERO)
    _check_number(findings, f"valuations[{index}].budget_sum", budget_sum, value["cash"])


def _replay(r, scenario, findings):
    intents_by_date, fill_map, transfer_map, expected_flows = _check_timing(r, scenario, findings)
    cash = scenario.initial_account.cash
    holdings = {s: scenario.initial_account.positions.get(s, ZERO) for s in scenario.bars[0].close}
    budgets = dict(scenario.initial_account.budgets)
    for index, (bar, value) in enumerate(zip(scenario.bars, r["valuations"])):
        if value["date"] != bar.date:
            findings.append({"layer": "timing", "path": f"valuations[{index}].date", "actual": value["date"], "expected": bar.date})
        flow = sum((D(x["amount"]) for x in expected_flows if x["date"] == bar.date), ZERO)
        cash += flow
        budgets["invest"] += flow
        available, sellable = dict(budgets), dict(holdings)
        for intent in intents_by_date.get(bar.date, ()):
            f = _bind_feedback(intent, fill_map, transfer_map, findings)
            if f is None:
                continue
            error = _intent_error(intent, available, sellable, bar.open, scenario.fees,
                                  scenario.execution["insufficient_cash"])
            if intent["kind"] == "transfer":
                _replay_transfer(intent, f, error, budgets, available, findings)
                continue
            if f["status"] == "rejected":
                _check_rejection(intent, f, error, findings)
                continue
            if error or f["status"] not in {"filled", "partial"} or f["rejection"] is not None:
                findings.append({"layer": "execution", "path": intent["intent_id"] + ".status",
                                 "message": f"invalid execution status or executed an invalid intent: {error}"})
                continue
            signed, delta = _check_fill(intent, f, bar, scenario, available, sellable, findings)
            holdings[intent["symbol"]] += signed
            cash += delta
            budgets[intent["budget"]] += delta
        _check_account(index, bar, value, flow, cash, holdings, budgets, findings)


def _check_metrics(result, scenario, findings):
    evaluation = evaluate(result, EvaluationSpec(tuple(scenario.expected_metrics)))
    for key, value in scenario.expected_metrics.items():
        tolerance = RETURN_TOLERANCE if key in {"time_weighted_return", "max_drawdown"} else TOLERANCE
        _check_number(findings, "evaluation." + key, evaluation.metrics[key], value, tolerance, "evaluation")


def _verify(result, scenario):
    r = plain(result)
    findings = []
    _validate_execution_engine(r["manifest"])
    if r["manifest"]["scenario"]["sha256"] != scenario.fingerprint:
        findings.append({"layer": "inputs", "path": "manifest.scenario.sha256", "message": "scenario hash mismatch"})

    if r["manifest"]["status"] != "completed":
        return [{"layer": "compatibility", "path": "manifest.status", "actual": r["manifest"]["status"], "expected": "completed"}]
    for key, expected in (("execution", plain(scenario.execution)),
                          ("currency", scenario.currency), ("fees", plain(scenario.fees))):
        if r["manifest"][key] != expected:
            findings.append({"layer": "inputs", "path": "manifest." + key, "message": "manifest disagrees with the scenario"})
    _replay(r, scenario, findings)
    if not findings and scenario.expected_metrics:
        _check_metrics(result, scenario, findings)
    return findings


def compare(left, right):
    """Compare run inputs and ledgers across execution engines."""
    a, b = plain(left), plain(right)
    _validate_execution_engine(a["manifest"])
    _validate_execution_engine(b["manifest"])
    differences = []

    def walk(x, y, path, layer):
        if isinstance(x, dict) and isinstance(y, dict):
            for key in sorted(set(x) | set(y)):
                walk(x.get(key), y.get(key), path + "." + key, layer)
        elif isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                differences.append({"layer": layer, "path": path + ".length", "left": len(x), "right": len(y)})
            for index, (xx, yy) in enumerate(zip(x, y)):
                walk(xx, yy, f"{path}[{index}]", layer)
        elif x != y:
            tolerance = ZERO if path.endswith((".fee", ".price")) else TOLERANCE
            numeric_fields = {"amount", "requested", "quantity", "price", "notional", "fee", "cash_delta", "residual",
                              "cash", "equity", "external_flow"}
            numeric = not path.startswith(("manifest.", "decisions[")) and (
                path.rsplit(".", 1)[-1] in numeric_fields or ".positions." in path or ".budgets." in path
            )
            try:
                if numeric and x is not None and y is not None and abs(D(x) - D(y)) <= tolerance:
                    return
            except (ValueError, InvalidOperation):
                pass
            differences.append({"layer": layer, "path": path, "left": x, "right": y})

    for key in ("status", "framework_version", "protocol", "strategy", "scenario", "parameters", "execution", "currency", "fees"):
        walk(a["manifest"][key], b["manifest"][key], "manifest." + key, "inputs")
    for section, layer in (("cashflows", "timing"), ("decisions", "strategy"), ("intents", "timing"),
                            ("transfers", "accounting"), ("fills", "execution"),
                            ("valuations", "accounting"), ("diagnostics", "verification")):
        walk(a[section], b[section], section, layer)
    return differences
