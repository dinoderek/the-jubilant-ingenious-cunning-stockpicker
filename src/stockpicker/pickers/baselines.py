"""The baselines: pickers that make no model calls.

Each trades only universe symbols the tick's snapshot prices, and keeps every
weight within the position cap the briefing states.

- `buy-and-hold-index`: at its first trade, the universe at the index's own
  weighting, price weights as for the Dow; it never trades again, so a symbol
  unpriced at that tick is never bought.
- `equal-weight`: rebalances to equal weights at every tick.
- `random`: weights drawn afresh at every tick from its `seed` setting and the
  tick's sequence number, so one seed always gives the same draws.
"""

from __future__ import annotations

import random
from decimal import Decimal

from stockpicker.core.types import PriceSnapshot, Symbol
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerSetup, Research
from stockpicker.pickers.registry import register
from stockpicker.pickers.weights import capped_weights, target_orders

_DRAWS = 1_000_000


def _priced(briefing: Briefing, prices: PriceSnapshot) -> list[Symbol]:
    return [s for s in briefing.constraints.universe if s in prices.prices]


@register("buy-and-hold-index")
class BuyAndHoldIndex:
    """Buys the universe at price weights once, then holds."""

    def __init__(self, setup: PickerSetup):
        setup.picker.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """Price weights if the run has never traded; otherwise no orders."""
        if briefing.positions or briefing.last_fills is not None:
            return Decision((), notes)
        scores = {s: prices.prices[s] for s in _priced(briefing, prices)}
        weights = capped_weights(scores, briefing.constraints.max_position_weight)
        orders = target_orders(weights, "price weight in the index")
        return Decision(orders, f"Bought {len(orders)} symbols at price weights; holding.")


@register("equal-weight")
class EqualWeight:
    """Rebalances to equal weights every tick."""

    def __init__(self, setup: PickerSetup):
        setup.picker.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """An equal weight for every priced universe symbol."""
        priced = _priced(briefing, prices)
        weights = capped_weights(
            dict.fromkeys(priced, Decimal(1)), briefing.constraints.max_position_weight
        )
        orders = target_orders(weights, "equal weight")
        return Decision(orders, f"Equal weights across {len(orders)} symbols.")


@register("random")
class RandomWeights:
    """Draws weights at random each tick, reproducibly from a seed."""

    def __init__(self, setup: PickerSetup):
        table = setup.picker.table()
        self.seed = table.integer("seed", 0)
        table.done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """Weights in proportion to draws seeded by the seed and the tick."""
        draws = random.Random(f"{self.seed}/{briefing.tick}")
        scores = {s: Decimal(draws.randrange(1, _DRAWS)) for s in _priced(briefing, prices)}
        weights = capped_weights(scores, briefing.constraints.max_position_weight)
        orders = target_orders(weights, f"random weight, seed {self.seed}")
        return Decision(orders, f"Random weights across {len(orders)} symbols.")
