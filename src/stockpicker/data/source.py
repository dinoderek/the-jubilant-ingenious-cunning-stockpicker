"""The market-data source interface.

A source returns raw history: prices and volumes as they traded, never adjusted
for later splits or dividends, plus the split and dividend records needed to
adjust them on read. A source that serves adjusted values (Yahoo does) undoes
the adjustment itself. Fetch times are not the source's business: capture
stamps them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from stockpicker.core.timeutil import require_utc
from stockpicker.core.types import Symbol


class ActionKind(StrEnum):
    """A corporate action that changes how earlier prices compare with later ones."""

    SPLIT = "split"
    DIVIDEND = "dividend"


@dataclass(frozen=True)
class RawBar:
    """One completed bar as it traded. `event_time` is when its session closed."""

    event_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        require_utc(self.event_time, "event_time")
        prices = (self.open, self.high, self.low, self.close)
        if not all(p.is_finite() and p > 0 for p in prices):
            raise ValueError("bar prices must be positive")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("bar low and high must bracket open and close")
        if self.volume < 0:
            raise ValueError("bar volume cannot be negative")


@dataclass(frozen=True)
class CorporateAction:
    """A split or a cash dividend, effective from `event_time` (its ex-date session's open).

    `value` is a split's ratio (new shares per old share: 4 for a four-for-one split)
    or a dividend's raw amount per share, as declared before any later split.
    """

    kind: ActionKind
    event_time: datetime
    value: Decimal

    def __post_init__(self) -> None:
        require_utc(self.event_time, "event_time")
        if not self.value.is_finite() or self.value <= 0:
            raise ValueError(f"a {self.kind} value must be positive, got {self.value}")


@dataclass(frozen=True)
class SymbolHistory:
    """What a source returned for one symbol."""

    bars: tuple[RawBar, ...]
    actions: tuple[CorporateAction, ...] = ()
    rejected: int = 0
    """Rows the source returned that are not valid bars, such as a low above the close."""


class SourceError(Exception):
    """A fetch failed as a whole, such as for a network error; capture retries it."""


class Source(Protocol):
    """Where market data comes from."""

    @property
    def name(self) -> str:
        """A short name, stored with every record the source supplied."""
        ...

    def fetch(self, symbols: Sequence[Symbol], start: datetime) -> Mapping[Symbol, SymbolHistory]:
        """Per symbol, the daily bars whose session closed at or after `start` and by now,
        and the splits and dividends of every session closing at or after `start`.

        A symbol the source has nothing for may be absent or have no bars. Raises
        SourceError when the whole fetch fails.
        """
        ...


class OpeningPrices(Protocol):
    """A source that knows what a session opened at."""

    @property
    def name(self) -> str:
        """A short name, stored with every record the source supplied."""
        ...

    def opening_prices(
        self, symbols: Sequence[Symbol], session_open: datetime
    ) -> Mapping[Symbol, Decimal]:
        """Per symbol, the price the session opening at `session_open` opened at, as
        traded (not adjusted for later splits).

        A symbol with no opening price is absent: the source does not know it, it did
        not trade, or the open has not printed. Nothing is returned before the session
        has opened.
        """
        ...


class EarningsDates(Protocol):
    """A source that knows when companies report earnings."""

    @property
    def name(self) -> str:
        """A short name, stored with every record the source supplied."""
        ...

    def earnings_dates(self, symbols: Sequence[Symbol]) -> Mapping[Symbol, tuple[datetime, ...]]:
        """Per symbol, every earnings date the source knows today, reported or scheduled,
        oldest first. A symbol the source has none for is absent."""
        ...
