"""The capture a live call makes before a cutoff, so the tick's price set counts its bars.

A current instant's price set counts only bars fetched by its cutoff, and the collector's
own capture runs after it. So a live call captures, ahead of the cutoff, the bars of the
session that last closed, for the members and for every symbol an earlier price set of the
universe covers (held symbols, which a run can still own).

It captures only when something is missing, so a call between ticks writes nothing: every
symbol's newest stored bar reaches that close, or the source already answered for the
symbol in a capture of that close, as for a halted symbol, whose bar never comes.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.records import read_jsonl
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol
from stockpicker.data.capture import (
    Capture,
    CaptureReport,
    Pacing,
    SourceFactory,
    default_start,
    latest_close,
)
from stockpicker.data.priceset import priced_before
from stockpicker.data.store import MarketStore
from stockpicker.universe.definition import UniverseDefinition

_CALENDAR_REACH = timedelta(days=21)
"""How far before now the calendar reaches: past the fortnight in which the latest close
is looked for."""
_CALENDAR_MARGIN = timedelta(days=7)


def capture_before_cutoff(
    data: DataDir, universe: UniverseDefinition, source: SourceFactory, pacing: Pacing
) -> CaptureReport | None:
    """Captures the members and held symbols' bars if the latest closed session's are not
    all stored or answered for; the report, or None if nothing was due. Raises
    UniverseError if now is before the membership's valid-from date."""
    now = pacing.now()
    members = universe.membership.members_at(now)
    symbols = tuple(sorted({*members, *priced_before(data, universe.name, now)}))
    expected = latest_close(TradingCalendar(universe.calendar, start=now - _CALENDAR_REACH), now)
    if expected is None:
        return None
    store = MarketStore(data)
    stored = store.latest_event_times(symbols)
    uncovered = {s for s, found in stored.items() if found is None or found < expected}
    if uncovered <= _answered(data, expected, now):
        return None
    start = default_start(store, members, now, universe.capture.lookback)
    calendar = TradingCalendar(universe.calendar, start=start - _CALENDAR_MARGIN)
    capture = Capture(source(calendar), store, calendar, universe.capture, pacing)
    return capture.run(symbols, start)


def _answered(data: DataDir, expected: datetime, now: datetime) -> set[Symbol]:
    """The symbols the source answered for in a capture of the close `expected`."""
    stamp = format_instant(expected)
    answered: set[Symbol] = set()
    for index in (partition_index(now) - 1, partition_index(now)):
        path = data.partition_file("captures", index)
        if path.is_file():
            for record in read_jsonl(path):
                if record.get("expected") == stamp:
                    answered |= {Symbol(s) for s in record.get("answered", [])}
    return answered
