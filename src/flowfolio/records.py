"""In-memory result records. JSON keeps financial values as decimal strings."""
from decimal import Decimal
from typing import Any, Literal, Required, TypedDict


class RunManifest(TypedDict):
    status: Literal["completed", "invalid", "unsupported"]
    framework_version: str
    protocol: str
    python: str
    execution_engine: dict[str, str]
    engine: dict[str, str]
    strategy: dict[str, str]
    scenario: dict[str, str]
    parameters: dict[str, Any]
    execution: dict[str, Any]
    currency: str
    fees: dict[str, Any]
    capabilities: list[str]


class CashFlowRecord(TypedDict):
    date: str
    amount: Decimal
    currency: str


class DecisionRecord(TypedDict):
    date: str
    state: dict[str, Any]
    intent_ids: list[str]


class _Action(TypedDict):
    date: str
    intent_id: str
    reason: str
    rule_id: str


class _Order(_Action):
    symbol: str
    side: str
    budget: str


class OrderRecord(_Order):
    kind: Literal["order"]
    amount: Decimal


class TransferRecord(_Action):
    kind: Literal["transfer"]
    source: str
    target: str
    amount: Decimal


IntentRecord = OrderRecord | TransferRecord


class OrderResponse(_Order):
    requested: Decimal
    quantity: Decimal
    price: Decimal | None
    notional: Decimal
    fee: Decimal
    cash_delta: Decimal
    residual: Decimal
    status: Literal["filled", "partial", "rejected"]
    rejection: str | None


class TransferResponse(TransferRecord):
    status: Literal["transferred", "rejected"]
    rejection: str | None


ActionResponse = OrderResponse | TransferResponse


class ValuationRecord(TypedDict):
    date: str
    cash: Decimal
    positions: dict[str, Decimal]
    budgets: dict[str, Decimal]
    equity: Decimal
    external_flow: Decimal


class Diagnostic(TypedDict, total=False):
    layer: Required[str]
    path: str
    code: str
    message: str
    actual: Any
    expected: Any
