"""Turning scores into target weights that the broker accepts."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_DOWN, Decimal

from stockpicker.core.types import Symbol, TargetWeightOrder

WEIGHT_PLACE = Decimal("0.000001")


def capped_weights(scores: Mapping[Symbol, Decimal], cap: Decimal) -> dict[Symbol, Decimal]:
    """Weights in proportion to the positive scores, none above `cap`, coming to at most 1.

    A weight the cap cuts gives its excess to the others in proportion to their scores,
    so the weights come to 1 unless every symbol is at the cap. Each is rounded down
    to `WEIGHT_PLACE`, so rounding never takes a weight over the cap or the total
    over 1, and written without trailing zeros. Symbols are in order; one whose
    weight rounds to 0 is left out.
    """
    if not 0 < cap <= 1:
        raise ValueError(f"the cap must be above 0 and at most 1, got {cap}")
    open_scores = {s: v for s, v in scores.items() if v > 0}
    weights: dict[Symbol, Decimal] = {}
    budget = Decimal(1)
    while open_scores:
        total = sum(open_scores.values(), Decimal(0))
        over = sorted(s for s, v in open_scores.items() if budget * v / total > cap)
        if not over:
            weights.update({s: budget * v / total for s, v in open_scores.items()})
            break
        for symbol in over:
            weights[symbol] = cap
            budget -= cap
            del open_scores[symbol]
    rounded = {s: w.quantize(WEIGHT_PLACE, rounding=ROUND_DOWN) for s, w in weights.items()}
    return {s: w.normalize() for s, w in sorted(rounded.items()) if w > 0}


def target_orders(weights: Mapping[Symbol, Decimal], reason: str) -> tuple[TargetWeightOrder, ...]:
    """One order per symbol, in symbol order, all with the same reason."""
    return tuple(TargetWeightOrder(s, w, reason) for s, w in sorted(weights.items()))
