"""Fill prices: what a tick's session opened at, saved once.

Orders decided at a tick fill at the opening prices of the first session opening
after the tick's instant. `FillPriceRecorder.record` fetches them once the open has
printed and saves them as an immutable record in `fills/`, filed in the partition of
the instant, keyed by the universe and instant; it needs no ID of its own. Prices are
as traded that session. A symbol with no opening price is listed as missing, so an
order for it can be rejected with a reason; but a gap is only saved once `SETTLE` has
passed since the open, so a symbol still waiting for its print, or a failed fetch,
is never saved as missing: until then `record` raises `PendingError`. A universe and
instant already saved return the saved record and write nothing. No picker reads a
fill-price record at the tick it serves. Schema 1:

    schema        1
    universe      the universe's name
    instant       the tick's instant
    session_open  when the session the prices are of opened
    source        the source that supplied them
    opens         per symbol with an opening price, the price as text
    missing       the symbols without one, sorted
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Symbol
from stockpicker.data.served import ServedError, keyed, price_of, symbols_of
from stockpicker.data.source import OpeningPrices
from stockpicker.ledger.filed import FILLS, FiledRecord, file_once, find_filed

SCHEMA = 1
SETTLE = timedelta(minutes=15)
"""How long after the open a symbol may still be waiting for its opening print."""


class PendingError(ServedError):
    """The opening prices may not have printed yet: the session has not opened, or it
    opened less than the settle period ago and some symbol has no price yet."""


@dataclass(frozen=True)
class FillPrices:
    """Saved opening prices for one universe and tick instant."""

    pointer: str
    universe: str
    instant: datetime
    session_open: datetime
    source: str
    opens: Mapping[Symbol, Decimal]
    missing: tuple[Symbol, ...]


def next_open(calendar: TradingCalendar, instant: datetime) -> datetime:
    """When the first session opening after the instant opens; the calendar must reach it."""
    for session in calendar.sessions_closing_after(instant):
        if session.open > instant:
            return session.open
    raise ServedError(f"the calendar has no session opening after {format_instant(instant)}")


def find_fill_prices(data: DataDir, universe: str, instant: datetime) -> FillPrices | None:
    """The saved fill prices for a universe at a tick instant, if there are any."""
    found = find_filed(data, FILLS, require_utc(instant, "instant"), keyed(universe, instant))
    return None if found is None else _fill_prices(found)


class FillPriceRecorder:
    """Records the opening prices a tick fills at."""

    def __init__(
        self,
        data: DataDir,
        source: OpeningPrices,
        calendar: TradingCalendar,
        settle: timedelta = SETTLE,
    ):
        self._data = data
        self._source = source
        self._calendar = calendar
        self._settle = settle

    def record(
        self, universe: str, instant: datetime, symbols: Sequence[Symbol], now: datetime
    ) -> FillPrices:
        """The saved fill prices for the universe at the instant, saving them first if new.

        Raises PendingError, saving nothing, when the session has not opened by `now`, or,
        until `settle` after the open, when any symbol lacks an opening price, since it may
        not have printed yet; after that, ServedError when no symbol has one. A failed fetch
        raises SourceError.
        A repeat for symbols other than the saved record's raises ServedError.
        """
        asked = tuple(sorted(set(symbols)))
        found = find_fill_prices(self._data, universe, instant)
        if found is not None:
            return _same_symbols(found, asked)
        session_open = next_open(self._calendar, instant)
        if now < session_open:
            raise PendingError(f"the session opening {format_instant(session_open)} has not opened")
        opens = dict(self._source.opening_prices(asked, session_open))
        if len(opens) < len(asked) and now < session_open + self._settle:
            raise PendingError(
                f"{len(asked) - len(opens)} symbols have no opening price yet; the session"
                f" opened {format_instant(session_open)} and may still be printing"
            )
        if not opens:
            raise ServedError(
                f"no symbol has an opening price for the session opening"
                f" {format_instant(session_open)}"
            )
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "universe": universe,
            "instant": format_instant(instant),
            "session_open": format_instant(session_open),
            "source": self._source.name,
            "opens": {symbol: str(opens[symbol]) for symbol in asked if symbol in opens},
            "missing": [symbol for symbol in asked if symbol not in opens],
        }
        filed = file_once(self._data, FILLS, instant, record, keyed(universe, instant))
        return _fill_prices(filed)


def _same_symbols(saved: FillPrices, asked: tuple[Symbol, ...]) -> FillPrices:
    held = tuple(sorted((*saved.opens, *saved.missing)))
    if held != asked:
        raise ServedError(
            f"{saved.pointer}: fill prices were saved for {list(held)}, not {list(asked)}"
        )
    return saved


def _fill_prices(filed: FiledRecord) -> FillPrices:
    record, where = filed.record, filed.pointer
    try:
        if record["schema"] != SCHEMA:
            raise ServedError(f"{where}: unknown fill-prices schema {record['schema']!r}")
        stored = record["opens"]
        if not isinstance(stored, dict):
            raise ServedError(f"{where}: opens must be an object")
        return FillPrices(
            pointer=where,
            universe=str(record["universe"]),
            instant=parse_instant(str(record["instant"])),
            session_open=parse_instant(str(record["session_open"])),
            source=str(record["source"]),
            opens={Symbol(s): price_of(price, where) for s, price in stored.items()},
            missing=symbols_of(record["missing"], where),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ServedError(f"{where}: not fill prices: {error}") from error
