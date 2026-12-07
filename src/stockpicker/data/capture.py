"""Capture: fetch a universe's bars, store them with their fetch time, report the gaps.

A batch must hold, for every symbol, a bar for the latest session that closed
between the start and the fetch. A symbol without one is missing: capture
fetches the missing symbols again, up to the configured number of retries,
waiting the backoff before the first retry and twice as long before each next
one. Symbols still missing are reported, in the returned report and as a record
in the data directory's `captures/` files.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.config import CaptureSettings
from stockpicker.core.records import append_jsonl
from stockpicker.core.timeutil import format_instant, require_utc, utc_now
from stockpicker.core.types import Symbol
from stockpicker.data.source import Source, SourceError, SymbolHistory
from stockpicker.data.store import MarketStore, Written
from stockpicker.universe.definition import UniverseDefinition

SourceFactory = Callable[[TradingCalendar], Source]
# Longer than any exchange closure, so the latest session is always in reach.
_SESSION_REACH = timedelta(days=14)
# The calendar reaches a week before the start: a bar's label can precede its close.
_CALENDAR_MARGIN = timedelta(days=7)


def latest_close(calendar: TradingCalendar, instant: datetime) -> datetime | None:
    """The close of the latest session that closed at or before the instant, if one
    closed in the fortnight before it and within the span the calendar covers."""
    since = max(require_utc(instant, "instant") - _SESSION_REACH, calendar.covers_from)
    latest: datetime | None = None
    for session in calendar.sessions_closing_after(since):
        if session.close > instant:
            break
        latest = session.close
    return latest


def default_start(
    store: MarketStore, symbols: Sequence[Symbol], now: datetime, lookback: timedelta
) -> datetime:
    """Where a capture with no start begins: the oldest of the symbols' newest stored
    bars, however old, so it fills every gap, with any split in it, and refetches
    revised bars. A symbol with no bars yet counts as `lookback` before now."""
    fresh = now - lookback
    latest = store.latest_event_times(symbols).values()
    return min((fresh if when is None else when for when in latest), default=fresh)


@dataclass(frozen=True)
class Pacing:
    """Where capture gets the time and how it waits: the real ones by default."""

    now: Callable[[], datetime] = utc_now
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class CaptureReport:
    """What one capture did."""

    source: str
    start: datetime
    finished: datetime
    symbols: tuple[Symbol, ...]
    attempts: int
    expected: datetime | None
    """The session close every symbol needed a bar for; None if none closed in the window."""
    missing: tuple[Symbol, ...]
    written: Written
    rejected: int
    answered: tuple[Symbol, ...] = ()
    """The symbols any batch returned bars for, whether or not the expected one: a
    symbol absent here got nothing back, such as in an outage."""

    def record(self) -> dict[str, Any]:
        """The report as a `captures/` record."""
        return {
            "source": self.source,
            "start": format_instant(self.start),
            "finished": format_instant(self.finished),
            "symbols": list(self.symbols),
            "attempts": self.attempts,
            "expected": None if self.expected is None else format_instant(self.expected),
            "missing": list(self.missing),
            "bars_written": self.written.bars,
            "actions_written": self.written.actions,
            "rejected": self.rejected,
            "answered": list(self.answered),
        }


@dataclass
class _Progress:
    attempts: int = 0
    written: Written = field(default_factory=Written)
    rejected: int = 0
    expected: datetime | None = None
    answered: set[Symbol] = field(default_factory=set)


class Capture:
    """Captures symbols from a source into a store."""

    def __init__(
        self,
        source: Source,
        store: MarketStore,
        calendar: TradingCalendar,
        settings: CaptureSettings,
        pacing: Pacing | None = None,
    ):
        """`calendar` must cover every session from the earliest start asked for."""
        self._source = source
        self._store = store
        self._calendar = calendar
        self._settings = settings
        self._pacing = pacing or Pacing()

    def run(self, symbols: Sequence[Symbol], start: datetime) -> CaptureReport:
        """Fetches the symbols from `start` to now, retrying missing ones, and records
        the report."""
        require_utc(start, "start")
        progress = _Progress()
        pending = list(dict.fromkeys(symbols))
        while True:
            pending = self._attempt(pending, start, progress)
            if not pending or progress.attempts > self._settings.retries:
                break
            wait = self._settings.backoff * 2 ** (progress.attempts - 1)
            self._pacing.sleep(wait.total_seconds())
        report = CaptureReport(
            source=self._source.name,
            start=start,
            finished=self._pacing.now(),
            symbols=tuple(dict.fromkeys(symbols)),
            attempts=progress.attempts,
            expected=progress.expected,
            missing=tuple(pending),
            written=progress.written,
            rejected=progress.rejected,
            answered=tuple(s for s in dict.fromkeys(symbols) if s in progress.answered),
        )
        append_jsonl(self._store.data.partition_path("captures", report.finished), report.record())
        return report

    def _attempt(self, symbols: list[Symbol], start: datetime, progress: _Progress) -> list[Symbol]:
        """Fetches and stores once; returns the symbols missing from the batch."""
        progress.attempts += 1
        try:
            fetched: Mapping[Symbol, SymbolHistory] = self._source.fetch(symbols, start)
        except SourceError:
            fetched = {}
        fetch_time = self._pacing.now()
        progress.written += self._store.write(fetched, fetch_time, self._source.name)
        progress.rejected += sum(history.rejected for history in fetched.values())
        progress.answered |= {symbol for symbol, history in fetched.items() if history.bars}
        expected = latest_close(self._calendar, fetch_time)
        progress.expected = expected if expected is not None and expected >= start else None
        return [s for s in symbols if not _covers(fetched.get(s), progress.expected, fetch_time)]


def _covers(history: SymbolHistory | None, expected: datetime | None, fetched: datetime) -> bool:
    """Whether a symbol's batch holds a complete bar for the expected close."""
    if expected is None:
        return True
    bars = history.bars if history else ()
    return any(expected <= bar.event_time <= fetched for bar in bars)


def capture_universe(
    universe: UniverseDefinition,
    store: MarketStore,
    source: SourceFactory,
    pacing: Pacing,
    start: datetime | None = None,
) -> CaptureReport:
    """Captures a universe's members as of now from `start`, or by default from
    `default_start`; raises UniverseError if now is before its membership's valid-from."""
    now = pacing.now()
    symbols = universe.membership.members_at(now)
    begin = start or default_start(store, symbols, now, universe.capture.lookback)
    calendar = TradingCalendar(universe.calendar, start=begin - _CALENDAR_MARGIN)
    capture = Capture(source(calendar), store, calendar, universe.capture, pacing)
    return capture.run(symbols, begin)
