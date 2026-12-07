"""Price sets: each symbol's price history up to a tick's cutoff, saved once.

A price set is the prices a tick serves. `save_price_set` reads the market store as
of the cutoff, which is the resolved universe's instant: bars whose session closed
by then, the latest `HISTORY_BARS` of each symbol, on the share basis of the cutoff
(split-adjusted; dividends are not added back), rounded to `SNAPSHOT_PLACE`. For a
past instant the read ignores when a bar was fetched; for the current one it also
needs the bar fetched by the cutoff. The set stores what it served, so a replay
never refetches. `priced_before` and `lacking_after` read every saved set of a
universe, so a caller can price the symbols earlier sets held. It is immutable: a
universe and instant already saved return the saved record and write nothing, even if
the store has changed since. Schema 1, one record in `prices/`, filed in the partition
of its instant:

    schema       1
    universe     the universe's name
    universe_id  the resolved universe's ID
    instant      the cutoff
    id           the price set's ID: the universe's name and a hash of the
                 universe ID, the instant, the symbols and the bars (`content_id`)
    symbols      the symbols asked for, sorted
    bars         per symbol with bars, oldest first, rows of
                 [event_time, open, high, low, close, volume]; prices as text
    missing      the symbols with no bar by the cutoff, sorted
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import content_id
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.core.types import Bar, Symbol
from stockpicker.data.adjust import Adjustment
from stockpicker.data.served import ServedError, keyed, price_of, symbols_of
from stockpicker.data.store import SNAPSHOT_PLACE, MarketStore
from stockpicker.ledger.filed import PRICES, FiledRecord, file_once, find_filed, find_where
from stockpicker.universe.builder import ResolvedUniverse

SCHEMA = 1
HISTORY_BARS = 260
"""How many of each symbol's latest bars a price set holds: about a year of sessions."""


@dataclass(frozen=True)
class PriceBar:
    """One served bar: when its session closed, and its prices on the cutoff's share basis."""

    event_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass(frozen=True)
class PriceSet:
    """A saved price set."""

    pointer: str
    universe: str
    universe_id: str
    instant: datetime
    id: str
    symbols: tuple[Symbol, ...]
    bars: Mapping[Symbol, tuple[PriceBar, ...]]
    missing: tuple[Symbol, ...]


def save_price_set(
    store: MarketStore, universe: ResolvedUniverse, symbols: Sequence[Symbol], *, past: bool
) -> PriceSet:
    """The saved price set for the universe at its instant, saving it first if new.

    `symbols` is every symbol to price; `past` says the instant is already behind us,
    so bars count whenever they were fetched. Raises ServedError with no symbols.
    """
    asked = tuple(sorted(set(symbols)))
    if not asked:
        raise ServedError("a price set needs at least one symbol")
    found = find_price_set(store.data, universe.universe, universe.instant)
    if found is not None:
        if found.symbols != asked:
            raise ServedError(
                f"{found.pointer}: the price set was saved for {list(found.symbols)},"
                f" not {list(asked)}"
            )
        return found
    served = {symbol: _served(store, symbol, universe.instant, past) for symbol in asked}
    bars = {symbol: [_row(bar) for bar in rows] for symbol, rows in served.items() if rows}
    stamp = format_instant(universe.instant)
    record: dict[str, Any] = {
        "schema": SCHEMA,
        "universe": universe.universe,
        "universe_id": universe.id,
        "instant": stamp,
        "id": content_id(
            universe.universe,
            {"universe": universe.id, "instant": stamp, "symbols": list(asked), "bars": bars},
        ),
        "symbols": list(asked),
        "bars": bars,
        "missing": [symbol for symbol in asked if symbol not in bars],
    }
    filed = file_once(
        store.data,
        PRICES,
        universe.instant,
        record,
        keyed(universe.universe, universe.instant),
    )
    return _price_set(filed)


def find_price_set(data: DataDir, universe: str, instant: datetime) -> PriceSet | None:
    """The saved price set for a universe at an instant, if there is one."""
    found = find_filed(data, PRICES, instant, keyed(universe, instant))
    return None if found is None else _price_set(found)


def priced_before(data: DataDir, universe: str, instant: datetime) -> tuple[Symbol, ...]:
    """Every symbol a saved price set of the universe at an earlier instant covers, sorted."""
    return tuple(sorted({s for at, held in _priced(data, universe) if at < instant for s in held}))


def lacking_after(
    data: DataDir, universe: str, instant: datetime, symbols: Iterable[Symbol]
) -> dict[datetime, tuple[Symbol, ...]]:
    """Per saved price set of the universe at a later instant that covers none of some of
    `symbols`, those symbols, sorted."""
    wanted = set(symbols)
    return {
        at: tuple(sorted(wanted - set(held)))
        for at, held in _priced(data, universe)
        if at > instant and not wanted <= set(held)
    }


def _priced(data: DataDir, universe: str) -> list[tuple[datetime, tuple[Symbol, ...]]]:
    """Each saved price set of the universe: its instant and symbols."""
    return [
        (parse_instant(str(f.record["instant"])), symbols_of(f.record["symbols"], f.pointer))
        for f in find_where(data, PRICES, "universe", universe)
    ]


def _served(store: MarketStore, symbol: Symbol, instant: datetime, past: bool) -> list[Bar]:
    bars = store.bars(symbol, instant, Adjustment.SPLITS, ignore_fetch_time=past)
    return bars[-HISTORY_BARS:]


def _row(bar: Bar) -> list[Any]:
    prices = (bar.open, bar.high, bar.low, bar.close)
    return [
        format_instant(bar.event_time),
        *(str(price.quantize(SNAPSHOT_PLACE)) for price in prices),
        bar.volume,
    ]


def _price_set(filed: FiledRecord) -> PriceSet:
    record, where = filed.record, filed.pointer
    try:
        if record["schema"] != SCHEMA:
            raise ServedError(f"{where}: unknown price-set schema {record['schema']!r}")
        symbols = symbols_of(record["symbols"], where)
        stored = record["bars"]
        if not isinstance(stored, dict):
            raise ServedError(f"{where}: bars must be an object")
        return PriceSet(
            pointer=where,
            universe=str(record["universe"]),
            universe_id=str(record["universe_id"]),
            instant=parse_instant(str(record["instant"])),
            id=str(record["id"]),
            symbols=symbols,
            bars={Symbol(s): tuple(_bar(row, where) for row in rows) for s, rows in stored.items()},
            missing=symbols_of(record["missing"], where),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ServedError(f"{where}: not a price set: {error}") from error


def _bar(row: Sequence[Any], where: str) -> PriceBar:
    when, *prices, volume = row
    opened, high, low, close = (price_of(price, where) for price in prices)
    return PriceBar(parse_instant(when), opened, high, low, close, int(volume))
