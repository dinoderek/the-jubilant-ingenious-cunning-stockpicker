"""The collector: one universe's package at one of its tick instants, and its fill prices.

`Collector.collect` takes a tick instant of the universe's cadence, the information
cutoff, and:

1. looks the package up by universe, instant and research settings; one already
   saved is the answer, and only its fill prices may still be collected;
2. refuses an instant more than the universe's `collection_window` before now;
3. resolves the universe (`stockpicker.universe.builder.resolve`);
4. fixes the price set over the members plus every symbol an earlier saved price set
   of the universe covers (`priced_before`), so a position in a dropped symbol can
   still be valued and sold. It refuses an instant whose price set would cover a
   symbol a later saved one does not, and captures their bars first. A member whose bar for the
   last session closing by the cutoff the price set would not serve fails the
   collection before the price set is saved, when the store holds that bar fetched
   too late or the source returned nothing for the member, so neither a late capture
   nor an outage is frozen into the package; a member the source answered without
   that bar, such as one halted, is served without it;
5. refreshes the members' earnings dates, collects the tick's research products and
   builds the research set over this tick and the earlier ticks of the cadence;
6. files the package (`stockpicker.collector.package`);
7. collects the fill prices over the price set's symbols.

Today and the past take one path. An instant is past once the session it fills at
has opened: its price set counts bars whatever their fetch time, and its opening
prices are known at once, or once the open has settled (`stockpicker.data.fills`).
For the current instant, the price set counts only bars fetched by the cutoff, and the
fill prices are `NotYet` until the open has printed; `Collector.fills` collects them
later. The collector's own capture runs after the cutoff, so a current instant needs
the members and held symbols captured before it.
Every step looks its record up before computing, so a repeat runs no session and
writes nothing.

Held symbols are those of the price sets saved when the price set is fixed, whether
or not their packages were filed, so a universe's instants are collected oldest
first: a price set fixed before an earlier one lacks the symbols that one alone
covers, and the earlier one is refused once that would matter.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from stockpicker.collector.package import Package, file_package, find_package
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_duration, format_instant, require_utc
from stockpicker.core.types import Symbol
from stockpicker.data.adjust import Adjustment
from stockpicker.data.capture import Capture, Pacing, default_start, latest_close
from stockpicker.data.earnings import refresh_earnings
from stockpicker.data.fills import FillPriceRecorder, FillPrices, PendingError, next_open
from stockpicker.data.priceset import (
    PriceSet,
    find_price_set,
    lacking_after,
    priced_before,
    save_price_set,
)
from stockpicker.data.source import EarningsDates, OpeningPrices, Source
from stockpicker.data.store import MarketStore
from stockpicker.pickers.session import Clock
from stockpicker.research.collect import ResearchTick, collect_products
from stockpicker.research.researchset import ResearchSet, build_research_set, find_research_set
from stockpicker.universe.builder import MembershipBuilder, ResolvedUniverse, resolve
from stockpicker.universe.definition import UniverseDefinition

_CALENDAR_MARGIN = timedelta(days=7)
"""How far before the earliest instant asked about the calendar reaches: a session's
label can precede its close."""


class MarketSource(Source, OpeningPrices, EarningsDates, Protocol):
    """A source of bars, opening prices and earnings dates, such as Yahoo."""


MarketFactory = Callable[[TradingCalendar], MarketSource]
"""Opens a market source over a calendar that covers every session it is asked about."""


class CollectError(Exception):
    """An instant the collector cannot collect: not a tick, not yet come, too old, or
    with members whose bars could not be fetched."""


@dataclass(frozen=True)
class NotYet:
    """Fill prices that cannot be saved yet: the open has not printed, or not settled."""

    session_open: datetime
    """When the session the orders fill in opens."""
    reason: str


@dataclass(frozen=True)
class Collected:
    """A package and its fill prices, or why they are not saved yet."""

    package: Package
    fills: FillPrices | NotYet


@dataclass(frozen=True)
class _Tick:
    """A tick instant on the universe's calendar: the earlier ticks, newest first, and
    whether the session it fills at had opened by now."""

    instant: datetime
    calendar: TradingCalendar
    earlier: tuple[datetime, ...]
    past: bool


class Collector:
    """Collects one universe's packages and fill prices."""

    def __init__(
        self,
        data: DataDir,
        universe: UniverseDefinition,
        source: MarketFactory,
        pacing: Pacing | None = None,
        clock: Clock = time.monotonic,
    ):
        """`source` opens the market source; `pacing` gives now and the capture's waits;
        `clock` times research sessions."""
        self._data = data
        self._universe = universe
        self._source = source
        self._pacing = pacing or Pacing()
        self._clock = clock

    def collect(self, instant: datetime) -> Collected:
        """The package at the instant and its fill prices, collecting what is not saved
        (module docstring). Raises CollectError for an instant that is not one of the
        cadence's ticks, is after now, or, with no package saved, is beyond the window,
        or for members with no bar to serve. Fill prices that cannot be saved after the
        open has settled raise ServedError, a failed fetch SourceError, and a research
        set or universe that cannot be built their own errors."""
        now = self._pacing.now()
        tick = self._tick(instant, now)
        settings = self._universe.research.digest()
        package = find_package(self._data, self._universe.name, tick.instant, settings)
        if package is None:
            self._within_window(tick.instant, now)
            package = self._package(tick, now)
        # Research can outlast the open: fill prices go by the time they are asked for.
        return Collected(package, self._fills(tick, package.symbols, self._pacing.now()))

    def check(self, instant: datetime) -> None:
        """Raises CollectError, collecting and writing nothing, if `collect` would refuse the
        instant at once: it is not a tick of the cadence, has not come yet, or, with no
        package saved, is beyond the window."""
        now = self._pacing.now()
        tick = self._tick(instant, now)
        settings = self._universe.research.digest()
        if find_package(self._data, self._universe.name, tick.instant, settings) is None:
            self._within_window(tick.instant, now)

    def fills(self, instant: datetime) -> FillPrices | NotYet:
        """The fill prices at the instant, collecting them if the open has printed.

        Raises CollectError if no package is saved at the instant under the universe's
        research settings, and otherwise as `collect` does for fill prices.
        """
        now = self._pacing.now()
        tick = self._tick(instant, now)
        settings = self._universe.research.digest()
        package = find_package(self._data, self._universe.name, tick.instant, settings)
        if package is None:
            raise CollectError(
                f"universe {self._universe.name} has no package at"
                f" {format_instant(tick.instant)}; collect it first"
            )
        return self._fills(tick, package.symbols, now)

    def _tick(self, instant: datetime, now: datetime) -> _Tick:
        require_utc(instant, "instant")
        stamp = format_instant(instant)
        if instant > now:
            raise CollectError(f"{stamp} has not come yet")
        lookback = self._universe.research.feed_lookback
        # Wide enough for the earlier ticks wanted, holidays included.
        reach = timedelta(days=14 + 3 * lookback)
        calendar = TradingCalendar(self._universe.calendar, start=instant - reach)
        instants = self._instants(calendar, instant - reach)
        before: list[datetime] = []
        at = next(instants, None)
        while at is not None and at < instant:
            before.append(at)
            at = next(instants, None)
        if at != instant:
            raise CollectError(f"{stamp} is not a tick of universe {self._universe.name}'s cadence")
        earlier = tuple(reversed(before[-(lookback + 1) :]))
        past = now >= next_open(calendar, instant)
        return _Tick(instant, calendar, earlier, past)

    def _instants(self, calendar: TradingCalendar, since: datetime) -> Iterator[datetime]:
        cadence = self._universe.timing.cadence
        for session in calendar.sessions_closing_after(since):
            yield from (at for at in cadence.instants(session) if at > since)

    def _within_window(self, instant: datetime, now: datetime) -> None:
        window = self._universe.collection_window
        if instant < now - window:
            raise CollectError(
                f"{format_instant(instant)} is beyond universe {self._universe.name}'s"
                f" collection window of {format_duration(window)} before"
                f" {format_instant(now)}"
            )

    def _package(self, tick: _Tick, now: datetime) -> Package:
        universe = resolve(self._data, MembershipBuilder.of(self._universe), tick.instant)
        prices = self._prices(tick, universe, now)
        research = self._research(tick, universe, now)
        return file_package(self._data, universe, prices, research)

    def _prices(self, tick: _Tick, universe: ResolvedUniverse, now: datetime) -> PriceSet:
        store = MarketStore(self._data)
        found = find_price_set(self._data, universe.universe, tick.instant)
        if found is not None:
            return found
        held = priced_before(self._data, universe.universe, tick.instant)
        symbols = tuple(sorted({*universe.symbols, *held}))
        self._in_order(tick.instant, symbols)
        answered = self._capture(store, universe.symbols, symbols, tick.instant, now)
        unserved = [s for s in universe.symbols if _unserved(store, s, tick, s not in answered)]
        if unserved:
            raise CollectError(
                f"no bar of {', '.join(unserved)} for the last session closing by"
                f" {format_instant(tick.instant)} would be served: the source returned nothing"
                " for it, or it was fetched after the cutoff; nothing was saved, collect again"
                " once the source answers, or after the open"
            )
        return save_price_set(store, universe, symbols, past=tick.past)

    def _in_order(self, instant: datetime, symbols: tuple[Symbol, ...]) -> None:
        """Refuses an instant whose price set would cover a symbol a later saved price set
        of the universe does not, so a run could buy what it then cannot value."""
        lacking = lacking_after(self._data, self._universe.name, instant, symbols)
        if lacking:
            later, gone = min(lacking.items())
            raise CollectError(
                f"the price set at {format_instant(later)}, collected first, does not cover"
                f" {', '.join(gone)}, which {format_instant(instant)} would; collect a"
                " universe's instants oldest first"
            )

    def _capture(
        self,
        store: MarketStore,
        members: tuple[Symbol, ...],
        symbols: tuple[Symbol, ...],
        instant: datetime,
        now: datetime,
    ) -> tuple[Symbol, ...]:
        """Fetches the symbols' bars from where the store leaves off for the members, or
        the capture lookback before the instant if that is earlier, so a held symbol the
        source no longer serves never pushes the start back; returns the symbols the
        source returned bars for."""
        settings = self._universe.capture
        start = min(
            default_start(store, members, now, settings.lookback), instant - settings.lookback
        )
        calendar = TradingCalendar(self._universe.calendar, start=start - _CALENDAR_MARGIN)
        capture = Capture(self._source(calendar), store, calendar, settings, self._pacing)
        return capture.run(symbols, start).answered

    def _research(self, tick: _Tick, universe: ResolvedUniverse, now: datetime) -> ResearchSet:
        settings = self._universe.research
        found = find_research_set(self._data, universe.universe, tick.instant, settings.digest())
        if found is not None:
            return found
        refresh_earnings(self._data, self._source(tick.calendar), universe.symbols, now)
        since = tick.earlier[0]
        products = collect_products(
            self._data, ResearchTick(universe, settings, since), self._clock
        )
        if products.halted:
            raise CollectError("research hit a session usage limit; collect again when it resets")
        return build_research_set(self._data, universe, settings, tick.earlier)

    def _fills(
        self, tick: _Tick, symbols: tuple[Symbol, ...], now: datetime
    ) -> FillPrices | NotYet:
        recorder = FillPriceRecorder(self._data, self._source(tick.calendar), tick.calendar)
        try:
            return recorder.record(self._universe.name, tick.instant, symbols, now)
        except PendingError as error:
            return NotYet(next_open(tick.calendar, tick.instant), str(error))


def _unserved(store: MarketStore, symbol: Symbol, tick: _Tick, unanswered: bool) -> bool:
    """Whether the price set would lack the symbol's bar for the last session closing by
    the cutoff, though the store holds it fetched too late or the source returned nothing
    for the symbol. A symbol the source answered without that bar, such as one halted,
    is served without it."""
    expected = latest_close(tick.calendar, tick.instant)
    if expected is None or _has(store, symbol, tick.instant, expected, tick.past):
        return False
    return unanswered or _has(store, symbol, tick.instant, expected, True)


def _has(store: MarketStore, symbol: Symbol, at: datetime, close: datetime, late: bool) -> bool:
    """Whether the store's bars as of `at` reach the session closing at `close`; `late`
    counts bars whenever they were fetched."""
    bars = store.bars(symbol, at, Adjustment.SPLITS, ignore_fetch_time=late)
    return bool(bars) and bars[-1].event_time >= close
