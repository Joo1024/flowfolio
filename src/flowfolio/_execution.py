"""Internal budget, order and recording state owned by a single Run."""
from . import protocol
from .model import (
    ActionResponse, D, Fill, OrderResponse, RunResult, TransferIntent,
    TransferResponse, ZERO, freeze, plain,
)


class BudgetLedger:
    """Settled balances persist. Reservations only constrain the current batch."""

    def __init__(self, budgets):
        self.balances = dict(budgets)

    @property
    def total(self):
        return sum(self.balances.values(), ZERO)

    def credit(self, label, delta):
        self.balances[label] += delta

    def begin_batch(self):
        # Proceeds and actual fill adjustments become available next batch.
        self.available = dict(self.balances)

    def reserve(self, order: protocol.PreparedOrder):
        self.available[order.intent.budget] -= order.quantity * order.price + order.fee

    def transfer(self, intent: TransferIntent):
        amount = D(intent.amount)
        for ledger in (self.available, self.balances):
            ledger[intent.source] -= amount
            ledger[intent.target] += amount


class TrajectoryRecorder:
    """Write protocol rows to the result, detaching each mutable snapshot."""

    def __init__(self, result: RunResult):
        self.result = result

    def contribution(self, day, amount, currency):
        self.result.cashflows.append({"date": day, "amount": amount, "currency": currency})

    def decision(self, day, state):
        self.result.decisions.append({"date": day, "state": plain(state), "intent_ids": []})

    def intent(self, day, intent_id, intent):
        kind = "transfer" if isinstance(intent, TransferIntent) else "order"
        row = {"date": day, "intent_id": intent_id, "kind": kind, **plain(intent)}
        self.result.decisions[-1]["intent_ids"].append(intent_id)
        self.result.intents.append(row)
        return row

    def feedback(self, row: ActionResponse):
        if row.get("kind") == "transfer":
            self.result.transfers.append(row)
        else:
            self.result.fills.append(row)

    def diagnostics(self, findings):
        self.result.diagnostics.extend(findings)

    def finish_batch(self):
        # Protocol rejections can arrive before native fills.
        self.result.fills.sort(key=lambda row: row["intent_id"])

    def valuation(self, day, cash, positions, budgets, equity, external_flow):
        self.result.valuations.append({
            "date": day, "cash": cash, "positions": dict(positions),
            "budgets": dict(budgets), "equity": equity, "external_flow": external_flow,
        })


class OrderBatch:
    """Prepare one decision and match each native response to a pending order."""

    def __init__(self, day, ledger: BudgetLedger, recorder: TrajectoryRecorder):
        self.day = day
        self.ledger = ledger
        self.recorder = recorder
        self.pending: dict[str, protocol.PreparedOrder] = {}
        self._feedback = []

    def prepare(self, intents, positions, prices, fees, policy):
        self.ledger.begin_batch()
        holdings = dict(positions)
        for sequence, intent in enumerate(intents):
            intent_id = f"{self.day}:{sequence:04d}"
            order, error = protocol.prepare_request(
                intent_id, intent, prices, self.ledger.available, holdings, fees, policy
            )
            row = self.recorder.intent(self.day, intent_id, intent)
            if isinstance(intent, TransferIntent):
                if error is None:
                    self.ledger.transfer(intent)
                feedback: TransferResponse = {
                    **row, "status": "rejected" if error else "transferred", "rejection": error,
                }
                self._respond(feedback)
            elif error:
                self._reject(intent_id, intent, error)
            else:
                if intent.side == "buy":
                    self.ledger.reserve(order)
                else:
                    holdings[intent.symbol] -= order.quantity
                self.pending[intent_id] = order
        return list(self.pending.values())

    def _respond(self, row: ActionResponse):
        self.recorder.feedback(row)
        self._feedback.append(freeze(row))

    def _reject(self, intent_id, intent, error):
        row: OrderResponse = {
            "date": self.day, "intent_id": intent_id, "symbol": intent.symbol,
            "side": intent.side, "budget": intent.budget, "requested": D(intent.amount),
            "quantity": ZERO, "price": None, "notional": ZERO, "fee": ZERO,
            "cash_delta": ZERO, "residual": D(intent.amount),
            "status": "rejected", "rejection": error, "reason": intent.reason, "rule_id": intent.rule_id,
        }
        self._respond(row)

    def record_fill(self, order: protocol.PreparedOrder, fill: Fill):
        self.recorder.diagnostics(protocol.fill_differences(fill, order))
        intent = order.intent
        notional = fill.quantity * fill.price
        delta = -notional - fill.fee if intent.side == "buy" else notional - fill.fee
        self.ledger.credit(intent.budget, delta)
        row: OrderResponse = {
            "date": self.day, "intent_id": fill.intent_id, "symbol": intent.symbol,
            "side": intent.side, "budget": intent.budget, "requested": D(intent.amount),
            "quantity": fill.quantity, "price": fill.price, "notional": notional,
            "fee": fill.fee, "cash_delta": delta,
            "residual": D(intent.amount) + delta if intent.side == "buy" else D(intent.amount) - fill.quantity,
            "status": "partial" if order.partial else "filled", "rejection": None,
            "reason": intent.reason, "rule_id": intent.rule_id,
        }
        self._respond(row)

    def native_reject(self, order: protocol.PreparedOrder, reason):
        self._reject(order.intent_id, order.intent, "native:" + reason)
        self.recorder.diagnostics([{
            "layer": "execution", "path": order.intent_id,
            "message": "native engine rejected a protocol-affordable order: " + reason,
        }])

    def finish(self):
        if self.pending:
            raise RuntimeError("engine left orders without final feedback")
        self.recorder.finish_batch()
        return tuple(sorted(self._feedback, key=lambda row: row["intent_id"]))
