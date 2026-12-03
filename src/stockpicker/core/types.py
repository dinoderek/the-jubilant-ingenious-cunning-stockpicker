"""Core types: symbols, money, bars, price snapshots, orders, portfolio state and ticks.

Timestamps are timezone-aware UTC. Nothing here is keyed by a calendar date: a
moment is an instant, and a tick is a sequence number with its as-of instant.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NewType

from stockpicker.core.timeutil import require_utc

Symbol = NewType("Symbol", str)

_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z0-9]{1,2})?")


def parse_symbol(text: str) -> Symbol:
    """A ticker symbol: upper-case letters and digits, with an optional `.` or `-` class suffix."""
    if not _SYMBOL.fullmatch(text):
        raise ValueError(f"not a ticker symbol: {text!r}")
    return Symbol(text)


def _finite(value: Decimal, what: str) -> Decimal:
    if not value.is_finite():
        raise ValueError(f"{what} must be a finite number, got {value}")
    return value


@dataclass(frozen=True)
class Money:
    """An amount of one currency."""

    amount: Decimal
    currency: str = "USD"

    def __post_init__(self) -> None:
        _finite(self.amount, "amount")
        if not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ValueError(f"currency must be a three-letter code, got {self.currency!r}")

    def __add__(self, other: Money) -> Money:
        return Money(self.amount + self._same(other).amount, self.currency)

    def __sub__(self, other: Money) -> Money:
        return Money(self.amount - self._same(other).amount, self.currency)

    def scaled(self, factor: Decimal) -> Money:
        """This amount times a factor, in the same currency."""
        return Money(self.amount * factor, self.currency)

    def _same(self, other: Money) -> Money:
        if other.currency != self.currency:
            raise ValueError(f"cannot mix {self.currency} and {other.currency}")
        return other


@dataclass(frozen=True)
class Bar:
    """One price bar. `event_time` is when the bar closed; `fetch_time` when we got it."""

    symbol: Symbol
    event_time: datetime
    fetch_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        require_utc(self.event_time, "event_time")
        require_utc(self.fetch_time, "fetch_time")
        if self.fetch_time < self.event_time:
            raise ValueError("a bar cannot be fetched before its event time")
        prices = (self.open, self.high, self.low, self.close)
        if any(not _finite(p, "price") > 0 for p in prices):
            raise ValueError("bar prices must be positive")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("bar low and high must bracket open and close")
        if self.volume < 0:
            raise ValueError("bar volume cannot be negative")


@dataclass(frozen=True)
class PriceSnapshot:
    """The latest price per symbol as of one instant: the only prices a tick fills at."""

    as_of: datetime
    prices: Mapping[Symbol, Decimal]

    def __post_init__(self) -> None:
        require_utc(self.as_of, "as_of")
        object.__setattr__(self, "prices", dict(self.prices))
        if any(not _finite(p, "price") > 0 for p in self.prices.values()):
            raise ValueError("snapshot prices must be positive")


@dataclass(frozen=True)
class TargetWeightOrder:
    """A market order expressed as a target share of portfolio value for one symbol."""

    symbol: Symbol
    weight: Decimal
    reason: str

    def __post_init__(self) -> None:
        _finite(self.weight, "weight")


@dataclass(frozen=True)
class PortfolioState:
    """Cash and the quantity held of each symbol (fractional shares allowed)."""

    cash: Money
    positions: Mapping[Symbol, Decimal]

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", dict(self.positions))
        for quantity in self.positions.values():
            _finite(quantity, "quantity")

    def value(self, snapshot: PriceSnapshot) -> Money:
        """Cash plus every position at the snapshot's prices; a missing price is an error."""
        total = self.cash
        for symbol, quantity in self.positions.items():
            if symbol not in snapshot.prices:
                raise ValueError(f"no price for {symbol} in the snapshot")
            total = total + Money(quantity * snapshot.prices[symbol], self.cash.currency)
        return total


@dataclass(frozen=True)
class Tick:
    """A step of a run: a sequence number, its as-of instant, and when the next one is due."""

    sequence: int
    as_of: datetime
    next_due: datetime

    def __post_init__(self) -> None:
        if self.sequence < 1:
            raise ValueError("tick sequence numbers start at 1")
        require_utc(self.as_of, "as_of")
        require_utc(self.next_due, "next_due")
        if self.next_due <= self.as_of:
            raise ValueError("the next tick must be due after this one")
