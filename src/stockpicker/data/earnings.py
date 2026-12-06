"""Earnings dates: when each symbol reports, as the source knows them today.

`refresh_earnings` asks a source for each symbol's dates, reported and scheduled,
and files a record in `earnings/` for a symbol only when its dates differ from the
newest record, so a repeat writes nothing. `earnings_as_of` reads the newest record
and returns only the dates at or before an instant: whatever the source knows
today, a date after the instant never shows. The dates are only used to judge
whether a company file covers the latest reported quarter. Schema 1, filed in the
partition of the fetch:

    schema   1
    symbol   the ticker
    fetched  when the dates were fetched
    source   the source that supplied them
    dates    every earnings date known then, as instants, oldest first
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.index import current_index
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Symbol
from stockpicker.data.served import ServedError
from stockpicker.data.source import EarningsDates
from stockpicker.ledger.filed import EARNINGS, file_record

SCHEMA = 1
_NEWEST = """
SELECT body FROM records
WHERE kind = 'earnings' AND json_extract(body, '$.symbol') = ?
ORDER BY partition DESC, line DESC LIMIT 1
"""


@dataclass(frozen=True)
class EarningsRefresh:
    """What a refresh did: the symbols it filed new dates for, and those the source had none for."""

    written: tuple[Symbol, ...]
    missing: tuple[Symbol, ...]


def refresh_earnings(
    data: DataDir, source: EarningsDates, symbols: Sequence[Symbol], fetched: datetime
) -> EarningsRefresh:
    """Fetches the symbols' dates and files those that changed since the newest record."""
    stamp = format_instant(require_utc(fetched, "fetched"))
    asked = tuple(sorted(set(symbols)))
    dates = source.earnings_dates(asked)
    written: list[Symbol] = []
    for symbol in asked:
        found = tuple(sorted(set(dates.get(symbol, ()))))
        if not found or found == _newest(data, symbol):
            continue
        record = {
            "schema": SCHEMA,
            "symbol": symbol,
            "fetched": stamp,
            "source": source.name,
            "dates": [format_instant(date) for date in found],
        }
        file_record(data, EARNINGS, fetched, record)
        written.append(symbol)
    return EarningsRefresh(tuple(written), tuple(s for s in asked if not dates.get(s)))


def earnings_as_of(data: DataDir, symbol: Symbol, instant: datetime) -> tuple[datetime, ...] | None:
    """The newest record's earnings dates at or before the instant, oldest first;
    None if the symbol's dates were never fetched."""
    newest = _newest(data, symbol)
    if newest is None:
        return None
    return tuple(date for date in newest if date <= require_utc(instant, "instant"))


def _newest(data: DataDir, symbol: Symbol) -> tuple[datetime, ...] | None:
    connection = sqlite3.connect(current_index(data))
    try:
        row = connection.execute(_NEWEST, (symbol,)).fetchone()
    finally:
        connection.close()
    return None if row is None else _dates(row[0])


def _dates(body: str) -> tuple[datetime, ...]:
    record: dict[str, Any] = json.loads(body)
    try:
        if record["schema"] != SCHEMA:
            raise ServedError(f"unknown earnings schema {record['schema']!r}")
        return tuple(parse_instant(str(date)) for date in record["dates"])
    except (KeyError, TypeError, ValueError) as error:
        raise ServedError(f"not an earnings record: {error}") from error
