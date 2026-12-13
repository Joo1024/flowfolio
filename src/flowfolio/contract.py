"""Stable wire values shared by order preparation and independent verification."""
from enum import StrEnum


class CashPolicy(StrEnum):
    CLIP = "clip"
    REJECT = "reject"


class Rejection(StrEnum):
    MISSING_PROVENANCE = "missing_provenance"
    NONPOSITIVE_AMOUNT = "nonpositive_amount"
    INVALID_BUDGET_TRANSFER = "invalid_budget_transfer"
    INSUFFICIENT_BUDGET = "insufficient_budget"
    UNKNOWN_SYMBOL = "unknown_symbol"
    UNKNOWN_BUDGET = "unknown_budget"
    BUDGET_BELOW_MINIMUM_FILL = "budget_below_minimum_fill"
    INVALID_SIDE = "invalid_side"
    OVERSELL = "oversell"
    QUANTITY_BELOW_LOT = "quantity_below_lot"
    FEE_EXCEEDS_PROCEEDS = "fee_exceeds_proceeds"
