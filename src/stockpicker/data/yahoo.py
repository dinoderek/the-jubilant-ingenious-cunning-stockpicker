"""The Yahoo Finance source, through `yfinance`.

Only this module imports `yfinance`, which ships no type information: the stubs
in `typings/yfinance/` declare the part used here. Yahoo labels a daily bar with
its session's date and serves every price, volume and dividend already adjusted
for the splits it knows of at fetch time; this module turns the label into the
session's close and multiplies the split adjustment back out, so what it returns
is raw.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import yfinance
from yfinance.exceptions import YFException

from stockpicker.core.calendar import Session, TradingCalendar
from stockpicker.core.timeutil import require_utc, utc_now
from stockpicker.core.types import Symbol
from stockpicker.data.source import ActionKind, CorporateAction, RawBar, SymbolHistory

Row = tuple[datetime, Mapping[str, float]]
"""One row of Yahoo's daily history: the bar's label, and its columns by name."""
History = Callable[[Symbol, datetime], list[Row]]
"""Fetches a symbol's rows from a start instant to now."""

PRICE = Decimal("0.0001")
AMOUNT = Decimal("0.000001")
_PRICES = ("Open", "High", "Low", "Close")
_LABEL_SLACK = timedelta(days=1)

# yfinance logs every symbol it cannot find; capture reports missing symbols itself.
logging.getLogger("yfinance").setLevel(logging.CRITICAL)


def yahoo_history(symbol: Symbol, start: datetime) -> list[Row]:
    """Yahoo's unadjusted-for-dividends daily rows from a day before `start` to now.

    A day early, because a label is midnight at the exchange, before `start` on the
    same day. An unknown symbol, or a failed request, gives no rows.
    """
    try:
        frame = yfinance.Ticker(symbol).history(
            start=start - _LABEL_SLACK, interval="1d", actions=True, auto_adjust=False
        )
    except YFException, OSError:
        return []
    return [(label.to_pydatetime(), row) for label, row in frame.to_dict(orient="index").items()]


class YahooSource:
    """Daily bars, splits and dividends from Yahoo Finance, made raw."""

    name = "yahoo"

    def __init__(
        self,
        calendar: TradingCalendar,
        now: Callable[[], datetime] = utc_now,
        history: History = yahoo_history,
    ):
        """`calendar` must cover every session from the earliest start asked for."""
        self._calendar = calendar
        self._now = now
        self._history = history

    def fetch(self, symbols: Sequence[Symbol], start: datetime) -> Mapping[Symbol, SymbolHistory]:
        """See `Source.fetch`. A symbol Yahoo returns no rows for is absent."""
        require_utc(start, "start")
        fetched: dict[Symbol, SymbolHistory] = {}
        for symbol in symbols:
            rows = self._history(symbol, start)
            if rows:
                fetched[symbol] = self._convert(rows, start, self._now())
        return fetched

    def _convert(self, rows: list[Row], start: datetime, now: datetime) -> SymbolHistory:
        """The window's sessions: bars for those that closed by now, and the actions of
        all of them, including one still trading, whose split Yahoo already applies."""
        sessions: list[tuple[Session, Mapping[str, float]]] = []
        rejected = 0
        for label, row in rows:
            session = self._session(label)
            if session is None:
                rejected += 1
            elif session.close >= start:
                sessions.append((session, row))
        splits = [
            CorporateAction(ActionKind.SPLIT, s.open, _amount(row["Stock Splits"]))
            for s, row in sessions
            if _positive(row.get("Stock Splits"))
        ]
        unsplit = _Unsplit(splits)
        dividends = [
            CorporateAction(
                ActionKind.DIVIDEND,
                s.open,
                _amount(row["Dividends"], unsplit.factor(s.open)),
            )
            for s, row in sessions
            if _positive(row.get("Dividends"))
        ]
        bars: list[RawBar] = []
        for session, row in sessions:
            if session.close > now or _no_prices(row):
                continue  # still trading, or a row with only an action
            bar = _bar(session.close, row, unsplit.factor(session.close))
            if bar is None:
                rejected += 1
            else:
                bars.append(bar)
        return SymbolHistory(tuple(bars), (*splits, *dividends), rejected)

    def _session(self, label: datetime) -> Session | None:
        """The session a label names: the first to close after it, if it opens that day."""
        instant = label.astimezone(UTC)
        session = next(self._calendar.sessions_closing_after(instant), None)
        if session is None or session.open >= instant + _LABEL_SLACK:
            return None
        return session


class _Unsplit:
    """Undoes Yahoo's split adjustment: the product of every split after an instant."""

    def __init__(self, splits: list[CorporateAction]):
        self._splits = splits

    def factor(self, instant: datetime) -> Decimal:
        product = Decimal(1)
        for split in self._splits:
            if split.event_time > instant:
                product *= split.value
        return product


def _positive(value: float | None) -> bool:
    return value is not None and not math.isnan(value) and value > 0


def _amount(value: float, factor: Decimal = Decimal(1)) -> Decimal:
    """Yahoo's value times a factor, rounded once, after multiplying, so a refetch
    across a split rebuilds exactly the amount stored before it."""
    return (Decimal(repr(value)) * factor).quantize(AMOUNT)


def _no_prices(row: Mapping[str, float]) -> bool:
    return all(math.isnan(row.get(column, math.nan)) for column in _PRICES)


def _bar(close_time: datetime, row: Mapping[str, float], factor: Decimal) -> RawBar | None:
    """A raw bar from an adjusted row; None if the row is not a valid bar."""
    values = [row.get(column, math.nan) for column in (*_PRICES, "Volume")]
    if any(math.isnan(v) for v in values):
        return None
    opened, high, low, close = ((Decimal(repr(v)) * factor).quantize(PRICE) for v in values[:4])
    volume = int((Decimal(repr(values[4])) / factor).to_integral_value())
    try:
        return RawBar(close_time, opened, high, low, close, volume)
    except ValueError:
        return None
