"""The point-in-time market-data store.

Files (the source of truth), partitioned by fetch time, so a capture appends only
to the current partition:

    bars/<partition>.csv      symbol, event_time, fetch_time, open, high, low, close,
                              volume, source: one raw bar per row
    actions/<partition>.csv   symbol, kind, event_time, fetch_time, value, source:
                              one split or dividend per row

A write skips a record identical to the latest stored version of the same bar or
action, so a repeat capture adds nothing; a changed value is a new version.

Reads go through the SQLite index. Each connection derives two temporary tables
from its `records` rows, with instants as integer microseconds since the epoch:

    bars(symbol, event_us, fetch_us, partition, line, body)
    actions(symbol, kind, event_us, fetch_us, partition, line, body)

A read as of T sees only records whose event time and fetch time are both at or
before T, and of several versions of one bar or action, the latest fetched by T.
A read of a past instant can ignore fetch time instead: it sees every record whose
event time is at or before T, and of several versions, the latest fetched.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.index import current_index
from stockpicker.core.records import append_csv_rows
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Bar, PriceSnapshot, Symbol
from stockpicker.data.adjust import Adjustment, adjust, split_ratio
from stockpicker.data.source import ActionKind, CorporateAction, RawBar, SymbolHistory

BAR_COLUMNS = (
    *("symbol", "event_time", "fetch_time"),
    *("open", "high", "low", "close", "volume", "source"),
)
ACTION_COLUMNS = ("symbol", "kind", "event_time", "fetch_time", "value", "source")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Fills take prices to at most 8 decimal places; a split can leave a price with more.
SNAPSHOT_PLACE = Decimal("0.00000001")
_DERIVED = """
CREATE TEMP TABLE bars AS
SELECT json_extract(body, '$.symbol') AS symbol,
       micros(json_extract(body, '$.event_time')) AS event_us,
       micros(json_extract(body, '$.fetch_time')) AS fetch_us,
       partition, line, body
FROM records WHERE kind = 'bars';
CREATE INDEX temp.bars_key ON bars (symbol, event_us, fetch_us);
CREATE TEMP TABLE actions AS
SELECT json_extract(body, '$.symbol') AS symbol,
       json_extract(body, '$.kind') AS kind,
       micros(json_extract(body, '$.event_time')) AS event_us,
       micros(json_extract(body, '$.fetch_time')) AS fetch_us,
       partition, line, body
FROM records WHERE kind = 'actions';
CREATE INDEX temp.actions_key ON actions (symbol, kind, event_us, fetch_us);
"""
# The latest version of each bar of one symbol, among those known as of a time.
_BARS_AS_OF = """
SELECT body FROM (
    SELECT body, event_us, ROW_NUMBER() OVER (
        PARTITION BY event_us ORDER BY fetch_us DESC, partition DESC, line DESC
    ) AS version
    FROM bars WHERE symbol = :symbol AND event_us <= :t AND fetch_us <= :f
) WHERE version = 1 ORDER BY event_us
"""
_LATEST_BAR_AS_OF = """
SELECT body FROM bars WHERE symbol = :symbol AND event_us <= :t AND fetch_us <= :f
ORDER BY event_us DESC, fetch_us DESC, partition DESC, line DESC LIMIT 1
"""
_ACTIONS_AS_OF = """
SELECT body FROM (
    SELECT body, event_us, kind, ROW_NUMBER() OVER (
        PARTITION BY kind, event_us ORDER BY fetch_us DESC, partition DESC, line DESC
    ) AS version
    FROM actions WHERE symbol = :symbol AND event_us <= :t AND fetch_us <= :f
) WHERE version = 1 ORDER BY event_us, kind
"""
_FOREVER = 2**63 - 1
_LATEST_EVENT = "SELECT MAX(event_us) FROM bars WHERE symbol = :symbol"


@dataclass(frozen=True)
class Written:
    """How many records a write appended."""

    bars: int = 0
    actions: int = 0

    def __add__(self, other: Written) -> Written:
        return Written(self.bars + other.bars, self.actions + other.actions)


@dataclass(frozen=True)
class Quote:
    """A snapshot price, and the bar it came from."""

    price: Decimal
    event_time: datetime
    fetch_time: datetime


@dataclass(frozen=True)
class MarketSnapshot:
    """A tick's prices as of one instant, and how current each one is.

    A stale symbol keeps its last price, so held positions can still be valued; its
    quote's event time says how old the price is. A missing symbol has no bar at all
    as of the instant, so it has no price.
    """

    prices: PriceSnapshot
    quotes: Mapping[Symbol, Quote]
    stale: frozenset[Symbol]
    missing: frozenset[Symbol]


class MarketStore:
    """Raw bars and corporate actions in a data directory, read point in time."""

    def __init__(self, data: DataDir):
        self.data = data

    def write(
        self, fetched: Mapping[Symbol, SymbolHistory], fetch_time: datetime, source: str
    ) -> Written:
        """Appends what a fetch returned, stamped with its fetch time; returns the counts.

        A bar that closes after the fetch time is incomplete and skipped, as is any record
        identical to the latest stored version of the same bar or action.
        """
        stamp = format_instant(require_utc(fetch_time, "fetch_time"))
        bars: list[dict[str, str]] = []
        actions: list[dict[str, str]] = []
        with self._reader() as reader:
            for symbol in sorted(fetched):
                history = fetched[symbol]
                known_bars = reader.latest_bars(symbol)
                for bar in history.bars:
                    if bar.event_time <= fetch_time and known_bars.get(bar.event_time) != bar:
                        bars.append(_bar_row(symbol, bar, stamp, source))
                known_actions = reader.latest_actions(symbol)
                for action in history.actions:
                    if known_actions.get((action.kind, action.event_time)) != action:
                        actions.append(_action_row(symbol, action, stamp, source))
        append_csv_rows(self.data.partition_path("bars", fetch_time), BAR_COLUMNS, bars)
        append_csv_rows(self.data.partition_path("actions", fetch_time), ACTION_COLUMNS, actions)
        return Written(len(bars), len(actions))

    def bars(
        self,
        symbol: Symbol,
        as_of: datetime,
        adjustment: Adjustment = Adjustment.RAW,
        *,
        ignore_fetch_time: bool = False,
    ) -> list[Bar]:
        """The symbol's bars as of an instant, oldest first, adjusted as asked.

        With `ignore_fetch_time`, bars and actions count whenever they were fetched, as
        long as they took effect by the instant: for a past instant, collected later.
        """
        t = _micros(as_of)
        fetched = _FOREVER if ignore_fetch_time else None
        with self._reader() as reader:
            bars = [_bar(row) for row in reader.query(_BARS_AS_OF, symbol, t, fetched)]
            actions = reader.actions(symbol, t, fetched)
        return adjust(bars, actions, adjustment)

    def actions(self, symbol: Symbol, as_of: datetime) -> list[CorporateAction]:
        """The splits and dividends known as of an instant, oldest first."""
        with self._reader() as reader:
            return reader.actions(symbol, _micros(as_of))

    def latest_event_times(self, symbols: Sequence[Symbol]) -> dict[Symbol, datetime | None]:
        """When each symbol's newest stored bar closed, whenever it was fetched."""
        with self._reader() as reader:
            found = {
                symbol: reader.connection.execute(_LATEST_EVENT, {"symbol": symbol}).fetchone()[0]
                for symbol in symbols
            }
        return {
            symbol: None if micros is None else _EPOCH + timedelta(microseconds=micros)
            for symbol, micros in found.items()
        }

    def snapshot(
        self, symbols: Sequence[Symbol], as_of: datetime, current: datetime | None
    ) -> MarketSnapshot:
        """The latest price per symbol as of an instant, on that instant's share basis,
        rounded to `SNAPSHOT_PLACE`.

        A symbol whose latest bar closed before `current` (the close it should have, such
        as the latest session's) is stale; with no `current`, none is.
        """
        t = _micros(as_of)
        quotes: dict[Symbol, Quote] = {}
        with self._reader() as reader:
            for symbol in symbols:
                rows = reader.query(_LATEST_BAR_AS_OF, symbol, t)
                if rows:
                    bar = _bar(rows[0])
                    ratio = split_ratio(bar, reader.actions(symbol, t))
                    price = (bar.close / ratio).quantize(SNAPSHOT_PLACE)
                    quotes[symbol] = Quote(price, bar.event_time, bar.fetch_time)
        stale = {s for s, q in quotes.items() if current is not None and q.event_time < current}
        return MarketSnapshot(
            prices=PriceSnapshot(as_of, {s: q.price for s, q in quotes.items()}),
            quotes=quotes,
            stale=frozenset(stale),
            missing=frozenset(s for s in symbols if s not in quotes),
        )

    @contextmanager
    def _reader(self) -> Iterator[_Reader]:
        connection = sqlite3.connect(current_index(self.data))
        try:
            connection.create_function("micros", 1, _text_micros, deterministic=True)
            connection.executescript(_DERIVED)
            yield _Reader(connection)
        finally:
            connection.close()


class _Reader:
    """Queries over one connection's derived tables."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def query(
        self, sql: str, symbol: Symbol, t: int, fetched: int | None = None
    ) -> list[dict[str, Any]]:
        """Rows as of event time `t`, and of fetch time `fetched` (default `t`)."""
        params = {"symbol": symbol, "t": t, "f": t if fetched is None else fetched}
        return [json.loads(body) for (body,) in self.connection.execute(sql, params)]

    def actions(self, symbol: Symbol, t: int, fetched: int | None = None) -> list[CorporateAction]:
        return [_action(row) for row in self.query(_ACTIONS_AS_OF, symbol, t, fetched)]

    def latest_bars(self, symbol: Symbol) -> dict[datetime, RawBar]:
        """The latest stored version of each of the symbol's bars, by event time."""
        return {bar.event_time: _raw(bar) for bar in map(_bar, self._all(_BARS_AS_OF, symbol))}

    def latest_actions(self, symbol: Symbol) -> dict[tuple[ActionKind, datetime], CorporateAction]:
        """The latest stored version of each of the symbol's actions."""
        return {(a.kind, a.event_time): a for a in map(_action, self._all(_ACTIONS_AS_OF, symbol))}

    def _all(self, sql: str, symbol: Symbol) -> list[dict[str, Any]]:
        return self.query(sql, symbol, _FOREVER)


def _micros(instant: datetime) -> int:
    return (require_utc(instant) - _EPOCH) // timedelta(microseconds=1)


def _text_micros(text: str) -> int:
    return _micros(parse_instant(text))


def _bar_row(symbol: Symbol, bar: RawBar, fetch_time: str, source: str) -> dict[str, str]:
    return {
        "symbol": symbol,
        "event_time": format_instant(bar.event_time),
        "fetch_time": fetch_time,
        "open": str(bar.open),
        "high": str(bar.high),
        "low": str(bar.low),
        "close": str(bar.close),
        "volume": str(bar.volume),
        "source": source,
    }


def _action_row(
    symbol: Symbol, action: CorporateAction, fetch_time: str, source: str
) -> dict[str, str]:
    return {
        "symbol": symbol,
        "kind": action.kind.value,
        "event_time": format_instant(action.event_time),
        "fetch_time": fetch_time,
        "value": str(action.value),
        "source": source,
    }


def _bar(row: Mapping[str, Any]) -> Bar:
    return Bar(
        symbol=Symbol(row["symbol"]),
        event_time=parse_instant(row["event_time"]),
        fetch_time=parse_instant(row["fetch_time"]),
        open=Decimal(row["open"]),
        high=Decimal(row["high"]),
        low=Decimal(row["low"]),
        close=Decimal(row["close"]),
        volume=int(row["volume"]),
    )


def _raw(bar: Bar) -> RawBar:
    return RawBar(bar.event_time, bar.open, bar.high, bar.low, bar.close, bar.volume)


def _action(row: Mapping[str, Any]) -> CorporateAction:
    return CorporateAction(
        ActionKind(row["kind"]), parse_instant(row["event_time"]), Decimal(row["value"])
    )
