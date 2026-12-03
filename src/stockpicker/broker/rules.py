"""The broker's rules: what may be traded, what a trade costs, and the portfolio constraints."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from stockpicker.core.config import Portfolio
from stockpicker.core.types import Symbol

BPS = Decimal(10_000)
FRACTIONAL_STEP = Decimal("0.000001")
WHOLE_STEP = Decimal(1)


@dataclass(frozen=True)
class Rules:
    """The constraints one run trades under.

    Long-only is not a setting here: the broker never shorts, so it refuses a
    config that allows shorting (see `rules_for`).
    """

    universe: frozenset[Symbol]
    trade_cost_bps: Decimal
    max_position_weight: Decimal
    fractional_shares: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "universe", frozenset(self.universe))
        cost = self.trade_cost_bps
        if not cost.is_finite() or not 0 <= cost < BPS:
            raise ValueError(f"trade cost must be at least 0 and under {BPS} bps, got {cost}")
        cap = self.max_position_weight
        if not cap.is_finite() or not 0 < cap <= 1:
            raise ValueError(f"the position cap must be above 0 and at most 1, got {cap}")

    @property
    def cost_rate(self) -> Decimal:
        """The cost of a trade as a fraction of its notional value."""
        return self.trade_cost_bps / BPS

    @property
    def quantity_step(self) -> Decimal:
        """The smallest tradable quantity: a millionth of a share, or one whole share."""
        return FRACTIONAL_STEP if self.fractional_shares else WHOLE_STEP


def rules_for(universe: Iterable[Symbol], portfolio: Portfolio) -> Rules:
    """The rules an experiment's universe and portfolio settings describe."""
    if not portfolio.long_only:
        raise ValueError("the broker is long-only: shorting is not supported")
    return Rules(
        universe=frozenset(universe),
        trade_cost_bps=portfolio.trade_cost_bps,
        max_position_weight=portfolio.max_position_weight,
        fractional_shares=portfolio.fractional_shares,
    )
