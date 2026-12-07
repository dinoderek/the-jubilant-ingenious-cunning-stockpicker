"""The workspace's `prices/` directory: each symbol's bars up to the tick, and statistics.

Bars are read as of the snapshot's instant, so nothing after it shows, and put
on that instant's share basis (split-adjusted; dividends are not added back).
At most `HISTORY_BARS` of the latest bars are written.

    prices/<SYMBOL>.csv   time, open, high, low, close, volume: one bar per row,
                          oldest first; only symbols with bars get a file
    prices/summary.csv    one row per universe symbol, in universe order:

        symbol         the ticker
        price          the snapshot price: what an order for it fills at; blank if none
        price_time     when the latest bar closed
        bars           how many bars its file holds
        return_<n>     the close's change over the last n bars, as a fraction
        volatility_20  the standard deviation of the last 20 one-bar returns
        sma_<n>        the mean close of the last n bars
        high_60        the highest high of the last 60 bars
        low_60         the lowest low of the last 60 bars

A statistic is blank when there are too few bars for it. Prices are rounded to
the snapshot's places, other statistics to `STAT_PLACE`.

`render_prices` renders the same files as text from bars already in hand, for a
package's price set. There the summary's `price` column is named `last_close`:
the latest bar's close, which is not a price an order fills at.
"""

from __future__ import annotations

import csv
import io
import itertools
import statistics
from collections.abc import Callable, Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Bar, PriceSnapshot, Symbol
from stockpicker.data.adjust import Adjustment
from stockpicker.data.store import SNAPSHOT_PLACE, MarketStore

HISTORY_BARS = 260
STAT_PLACE = Decimal("0.000001")
SUMMARY = "summary.csv"
BAR_COLUMNS = ("time", "open", "high", "low", "close", "volume")

Statistic = Callable[[Sequence[Bar]], Decimal | None]


def _return(bars_back: int) -> Statistic:
    def compute(bars: Sequence[Bar]) -> Decimal | None:
        if len(bars) <= bars_back:
            return None
        return _round(bars[-1].close / bars[-1 - bars_back].close - 1)

    return compute


def _volatility(count: int) -> Statistic:
    def compute(bars: Sequence[Bar]) -> Decimal | None:
        if len(bars) <= count:
            return None
        closes = [b.close for b in bars[-count - 1 :]]
        returns = [after / before - 1 for before, after in itertools.pairwise(closes)]
        return _round(statistics.stdev(returns))

    return compute


def _mean_close(count: int) -> Statistic:
    def compute(bars: Sequence[Bar]) -> Decimal | None:
        if len(bars) < count:
            return None
        return _round(sum((b.close for b in bars[-count:]), Decimal(0)) / count)

    return compute


def _extreme(count: int, high: bool) -> Statistic:
    def compute(bars: Sequence[Bar]) -> Decimal | None:
        if len(bars) < count:
            return None
        window = bars[-count:]
        return _price(max(b.high for b in window) if high else min(b.low for b in window))

    return compute


STATISTICS: dict[str, Statistic] = {
    "return_1": _return(1),
    "return_5": _return(5),
    "return_20": _return(20),
    "return_60": _return(60),
    "volatility_20": _volatility(20),
    "sma_20": _mean_close(20),
    "sma_50": _mean_close(50),
    "high_60": _extreme(60, high=True),
    "low_60": _extreme(60, high=False),
}
LAST_CLOSE = "last_close"
SUMMARY_COLUMNS = ("symbol", "price", "price_time", "bars", *STATISTICS)


def write_prices(
    directory: Path, store: MarketStore, symbols: Sequence[Symbol], snapshot: PriceSnapshot
) -> None:
    """Writes `directory` (which must not exist) for the symbols, as of the snapshot."""
    bars = {s: store.bars(s, snapshot.as_of, Adjustment.SPLITS)[-HISTORY_BARS:] for s in symbols}
    files = _render(symbols, bars, snapshot.prices, "price")
    directory.mkdir()
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8", newline="")


def render_prices(
    symbols: Sequence[Symbol], bars: Mapping[Symbol, Sequence[Bar]]
) -> dict[str, str]:
    """The `prices/` files for the symbols, by file name, from their bars as served,
    oldest first: a bar file per symbol with bars, and a summary whose `last_close` is each
    symbol's latest close."""
    closes = {symbol: found[-1].close for symbol, found in bars.items() if found}
    return _render(symbols, bars, closes, LAST_CLOSE)


def _render(
    symbols: Sequence[Symbol],
    bars: Mapping[Symbol, Sequence[Bar]],
    prices: Mapping[Symbol, Decimal],
    price_column: str,
) -> dict[str, str]:
    files: dict[str, str] = {}
    rows: list[dict[str, str]] = []
    for symbol in symbols:
        found = bars.get(symbol, ())
        if found:
            files[f"{symbol}.csv"] = _csv(BAR_COLUMNS, [_bar_row(b) for b in found])
        row = summary_row(symbol, found, prices.get(symbol))
        rows.append({(price_column if k == "price" else k): v for k, v in row.items()})
    columns = [price_column if c == "price" else c for c in SUMMARY_COLUMNS]
    return {**files, SUMMARY: _csv(columns, rows)}


def summary_row(symbol: Symbol, bars: Sequence[Bar], price: Decimal | None) -> dict[str, str]:
    """A symbol's summary row from its bars, oldest first, and its snapshot price."""
    row = {
        "symbol": symbol,
        "price": _text(price),
        "price_time": format_instant(bars[-1].event_time) if bars else "",
        "bars": str(len(bars)),
    }
    row.update({name: _text(compute(bars)) for name, compute in STATISTICS.items()})
    return row


def _bar_row(bar: Bar) -> dict[str, str]:
    return {
        "time": format_instant(bar.event_time),
        "open": _text(_price(bar.open)),
        "high": _text(_price(bar.high)),
        "low": _text(_price(bar.low)),
        "close": _text(_price(bar.close)),
        "volume": str(bar.volume),
    }


def _csv(columns: Sequence[str], rows: Sequence[dict[str, str]]) -> str:
    handle = io.StringIO()
    writer = csv.DictWriter(handle, fieldnames=list(columns), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return handle.getvalue()


def _round(number: Decimal) -> Decimal:
    return number.quantize(STAT_PLACE, rounding=ROUND_HALF_EVEN)


def _price(number: Decimal) -> Decimal:
    return number.quantize(SNAPSHOT_PLACE, rounding=ROUND_HALF_EVEN)


def _text(number: Decimal | None) -> str:
    """A number in plain notation without trailing zeros; blank for none."""
    if number is None:
        return ""
    text = format(number.normalize(), "f")
    return "0" if text == "-0" else text
