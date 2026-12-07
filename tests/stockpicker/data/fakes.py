"""Fixture bars and a fake source for the market-data tests: no network."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from stockpicker.core.types import Symbol
from stockpicker.data.source import (
    ActionKind,
    CorporateAction,
    RawBar,
    SourceError,
    SymbolHistory,
)

AAPL = Symbol("AAPL")
MSFT = Symbol("MSFT")
KO = Symbol("KO")

# XNYS sessions around Thanksgiving 2026: the 26th is a holiday, the 27th closes early.
CLOSE_24 = datetime(2026, 11, 24, 21, tzinfo=UTC)
CLOSE_25 = datetime(2026, 11, 25, 21, tzinfo=UTC)
CLOSE_27 = datetime(2026, 11, 27, 18, tzinfo=UTC)
OPEN_30 = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
CLOSE_30 = datetime(2026, 11, 30, 21, tzinfo=UTC)
CLOSE_01 = datetime(2026, 12, 1, 21, tzinfo=UTC)
CLOSE_02 = datetime(2026, 12, 2, 21, tzinfo=UTC)


def bar(event_time: datetime, close: str, volume: int = 1000) -> RawBar:
    """A bar that opened, peaked and bottomed at its close."""
    price = Decimal(close)
    return RawBar(event_time, price, price, price, price, volume)


def split(event_time: datetime, ratio: str) -> CorporateAction:
    return CorporateAction(ActionKind.SPLIT, event_time, Decimal(ratio))


def dividend(event_time: datetime, amount: str) -> CorporateAction:
    return CorporateAction(ActionKind.DIVIDEND, event_time, Decimal(amount))


def history(*bars: RawBar, actions: Sequence[CorporateAction] = ()) -> SymbolHistory:
    return SymbolHistory(tuple(bars), tuple(actions))


class FakeSource:
    """Serves fixed histories, from the start asked for; drops or fails on cue.

    `drops[n]` names the symbols left out of the n-th fetch (counting from 0);
    `fail` lists the fetches, by number, that raise SourceError.
    """

    name = "fake"

    def __init__(
        self,
        histories: Mapping[Symbol, SymbolHistory],
        drops: Sequence[set[Symbol]] = (),
        fail: Sequence[int] = (),
    ):
        self.histories = dict(histories)
        self.drops = list(drops)
        self.fail = set(fail)
        self.calls: list[tuple[list[Symbol], datetime]] = []

    def fetch(self, symbols: Sequence[Symbol], start: datetime) -> dict[Symbol, SymbolHistory]:
        number = len(self.calls)
        self.calls.append((list(symbols), start))
        if number in self.fail:
            raise SourceError("the network is down")
        dropped = self.drops[number] if number < len(self.drops) else set()
        return {
            symbol: SymbolHistory(
                tuple(b for b in self.histories[symbol].bars if b.event_time >= start),
                tuple(a for a in self.histories[symbol].actions if a.event_time >= start),
            )
            for symbol in symbols
            if symbol in self.histories and symbol not in dropped
        }


class FakeTime:
    """A clock that moves only when told to, or when slept on; records each sleep."""

    def __init__(self, now: datetime):
        self.current = now
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class FakeOpens:
    """Serves fixed opening prices by session open, for the symbols it knows; records calls."""

    name = "fake"

    def __init__(self, opens: Mapping[datetime, Mapping[Symbol, Decimal]]):
        self.opens = dict(opens)
        self.calls: list[tuple[list[Symbol], datetime]] = []

    def opening_prices(
        self, symbols: Sequence[Symbol], session_open: datetime
    ) -> dict[Symbol, Decimal]:
        self.calls.append((list(symbols), session_open))
        known = self.opens.get(session_open, {})
        return {symbol: known[symbol] for symbol in symbols if symbol in known}


class FakeEarnings:
    """Serves fixed earnings dates for the symbols it knows; records calls."""

    name = "fake"

    def __init__(self, dates: Mapping[Symbol, Sequence[datetime]]):
        self.dates = {symbol: tuple(found) for symbol, found in dates.items()}
        self.calls: list[list[Symbol]] = []

    def earnings_dates(self, symbols: Sequence[Symbol]) -> dict[Symbol, tuple[datetime, ...]]:
        self.calls.append(list(symbols))
        return {symbol: self.dates[symbol] for symbol in symbols if self.dates.get(symbol)}


class FakeMarket:
    """A fake source of bars, opening prices and earnings dates in one, as Yahoo is."""

    name = "fake"

    def __init__(self, bars: FakeSource, opens: FakeOpens, earnings: FakeEarnings | None = None):
        self.bars = bars
        self.opens = opens
        self.earnings = earnings or FakeEarnings({})

    def fetch(self, symbols: Sequence[Symbol], start: datetime) -> dict[Symbol, SymbolHistory]:
        return self.bars.fetch(symbols, start)

    def opening_prices(
        self, symbols: Sequence[Symbol], session_open: datetime
    ) -> dict[Symbol, Decimal]:
        return self.opens.opening_prices(symbols, session_open)

    def earnings_dates(self, symbols: Sequence[Symbol]) -> dict[Symbol, tuple[datetime, ...]]:
        return self.earnings.earnings_dates(symbols)
