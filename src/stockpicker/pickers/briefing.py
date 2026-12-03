"""The briefing: what a picker is told about its run at one tick.

`Briefing.to_data` is the JSON object the ledger records and the Claude
picker's workspace holds as `briefing.json`. Numbers are decimal strings, so
they read back exactly; instants are UTC text. Schema 1:

    schema       1
    run, tick    the run's ID and the tick's sequence number
    now          the tick's as-of instant
    prices_as_of the instant the snapshot's prices are as of, at or after now
    next_tick    when the next tick is due
    currency     the run's currency; every amount below is in it
    cash         cash before this tick's trades
    positions    [{symbol, quantity, price, value, weight}], by symbol; price is the
                 latest snapshot price (null, with value and weight, while unpriced),
                 weight a fraction of the portfolio's value
    last_fills   {tick, fills: [{symbol, quantity, price, cost}]}: the fills of the
                 latest earlier tick that had any (quantity negative for a sale), or null
    performance  starting_value, value (before this tick's trades), return_since_start,
                 return_since_last_tick (since the latest earlier valuation), peak_value,
                 drawdown (value against the peak, at most 0); returns are fractions;
                 null where a value is unknown
    constraints  universe, long_only, fractional_shares, max_position_weight,
                 trade_cost_bps
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol

SCHEMA = 1


@dataclass(frozen=True)
class Position:
    """A holding: its quantity, and its price, value and weight (None while unpriced)."""

    symbol: Symbol
    quantity: Decimal
    price: Decimal | None
    value: Decimal | None
    weight: Decimal | None


@dataclass(frozen=True)
class PastFill:
    """A fill of an earlier tick: `quantity` shares (negative sells) at `price`, paying `cost`."""

    symbol: Symbol
    quantity: Decimal
    price: Decimal
    cost: Decimal


@dataclass(frozen=True)
class LastFills:
    """The fills of the latest earlier tick that had any."""

    tick: int
    fills: tuple[PastFill, ...]


@dataclass(frozen=True)
class Performance:
    """How the run has done, in its currency; returns are fractions (0.01 is 1%)."""

    starting_value: Decimal
    value: Decimal | None
    return_since_start: Decimal | None
    return_since_last_tick: Decimal | None
    peak_value: Decimal | None
    drawdown: Decimal | None


@dataclass(frozen=True)
class Constraints:
    """The rules the run's orders trade under."""

    universe: tuple[Symbol, ...]
    long_only: bool
    fractional_shares: bool
    max_position_weight: Decimal
    trade_cost_bps: Decimal


@dataclass(frozen=True)
class Briefing:
    """A run's situation at one tick, before it trades."""

    run: str
    tick: int
    now: datetime
    prices_as_of: datetime
    next_tick: datetime
    currency: str
    cash: Decimal
    positions: tuple[Position, ...]
    last_fills: LastFills | None
    performance: Performance
    constraints: Constraints

    def to_data(self) -> dict[str, Any]:
        """The briefing as a JSON object (module docstring)."""
        last = self.last_fills
        return {
            "schema": SCHEMA,
            "run": self.run,
            "tick": self.tick,
            "now": format_instant(self.now),
            "prices_as_of": format_instant(self.prices_as_of),
            "next_tick": format_instant(self.next_tick),
            "currency": self.currency,
            "cash": str(self.cash),
            "positions": [
                {
                    "symbol": p.symbol,
                    "quantity": str(p.quantity),
                    "price": _text(p.price),
                    "value": _text(p.value),
                    "weight": _text(p.weight),
                }
                for p in self.positions
            ],
            "last_fills": None
            if last is None
            else {"tick": last.tick, "fills": [_fill(f) for f in last.fills]},
            "performance": {
                "starting_value": str(self.performance.starting_value),
                "value": _text(self.performance.value),
                "return_since_start": _text(self.performance.return_since_start),
                "return_since_last_tick": _text(self.performance.return_since_last_tick),
                "peak_value": _text(self.performance.peak_value),
                "drawdown": _text(self.performance.drawdown),
            },
            "constraints": {
                "universe": list(self.constraints.universe),
                "long_only": self.constraints.long_only,
                "fractional_shares": self.constraints.fractional_shares,
                "max_position_weight": str(self.constraints.max_position_weight),
                "trade_cost_bps": str(self.constraints.trade_cost_bps),
            },
        }


def _fill(fill: PastFill) -> dict[str, str]:
    return {
        "symbol": fill.symbol,
        "quantity": str(fill.quantity),
        "price": str(fill.price),
        "cost": str(fill.cost),
    }


def _text(number: Decimal | None) -> str | None:
    return None if number is None else str(number)
