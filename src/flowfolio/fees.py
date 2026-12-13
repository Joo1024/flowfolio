"""Execution-time quotes shared by order sizing, native engines and verification."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar, Protocol


@dataclass(frozen=True)
class ExecutionQuote:
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal


class FeePolicy(Protocol):
    """Pure, stateless quotation. Buy cost including the rounded fee must be monotone."""

    monotone_buy_cost: ClassVar[bool]

    def raw_fee(self, order: ExecutionQuote) -> Decimal:
        """Return a finite, nonnegative fee before rounding."""
        ...


def quote_fee(policy: FeePolicy, symbol: str, side: str, quantity: Decimal, price: Decimal) -> Decimal:
    """Apply the protocol's zero-fill and per-order rounding rules exactly once."""
    if not quantity:
        return Decimal(0)
    amount = policy.raw_fee(ExecutionQuote(symbol, side, quantity, price))
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
        raise ValueError("fee policy must quote a finite, nonnegative Decimal")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FeeModel:
    fixed: Decimal = Decimal(0)
    rate: Decimal = Decimal(0)
    monotone_buy_cost: ClassVar[bool] = True

    def raw_fee(self, order: ExecutionQuote) -> Decimal:
        return self.fixed + self.rate * abs(order.quantity * order.price)

    def calculate(self, quantity: Decimal, price: Decimal) -> Decimal:
        """Compatibility API for the original symbol- and side-independent model."""
        return quote_fee(self, "", "buy", quantity, price)


@dataclass(frozen=True)
class MinimumFeeModel(FeeModel):
    minimum: Decimal = Decimal(0)

    def raw_fee(self, order: ExecutionQuote) -> Decimal:
        return max(self.minimum, super().raw_fee(order))
