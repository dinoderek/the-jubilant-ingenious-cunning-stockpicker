"""The workspace's price files: bars as of the tick, split-adjusted, and their statistics."""

import csv
import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from stockpicker.core.types import Bar
from stockpicker.pickers.pricefiles import (
    BAR_COLUMNS,
    LAST_CLOSE,
    STATISTICS,
    SUMMARY_COLUMNS,
    render_prices,
    summary_row,
)
from tests.stockpicker.data.fakes import AAPL, KO

START = datetime(2026, 1, 1, 21, tzinfo=UTC)


def closes(*prices: str) -> list[Bar]:
    return [
        Bar(AAPL, START + timedelta(days=i), START + timedelta(days=i), p, p, p, p, 10)
        for i, p in enumerate(Decimal(x) for x in prices)
    ]


def read(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_statistics_need_enough_bars() -> None:
    row = summary_row(AAPL, closes("10", "11"))
    assert list(row) == list(SUMMARY_COLUMNS)
    assert row[LAST_CLOSE] == "11"
    assert (row["bars"], row["return_1"]) == ("2", "0.1")
    assert all(row[name] == "" for name in STATISTICS if name != "return_1")
    empty = summary_row(KO, [])
    assert empty == {**dict.fromkeys(SUMMARY_COLUMNS, ""), "symbol": "KO", "bars": "0"}


def test_statistics_over_a_long_history() -> None:
    prices = [str(100 + i) for i in range(70)]  # 100 to 169, rising by 1
    row = summary_row(AAPL, closes(*prices))
    assert row["return_1"] == "0.005952"  # 169 / 168 - 1
    assert row["return_5"] == "0.030488"  # 169 / 164 - 1
    assert row["return_60"] == "0.550459"  # 169 / 109 - 1
    assert row["sma_20"] == "159.5"
    assert row["sma_50"] == "144.5"
    assert (row["high_60"], row["low_60"]) == ("169", "110")
    assert Decimal(row["volatility_20"]) > 0
    flat = summary_row(AAPL, closes(*["5"] * 30))
    assert (flat["volatility_20"], flat["return_20"]) == ("0", "0")


def test_rendered_prices_hold_the_files_of_the_bars_in_hand_with_a_last_close_column() -> None:
    files = render_prices([AAPL, KO], {AAPL: closes("10", "11", "12")})
    assert sorted(files) == ["AAPL.csv", "summary.csv"]
    assert files["AAPL.csv"].splitlines()[0] == ",".join(BAR_COLUMNS)
    assert len(files["AAPL.csv"].splitlines()) == 4
    summary = files["summary.csv"].splitlines()
    assert summary[0].split(",")[:4] == ["symbol", LAST_CLOSE, "price_time", "bars"]
    assert summary[1].startswith("AAPL,12,2026-01-03T21:00:00Z,3,0.090909,")
    assert summary[2].startswith("KO,,,0,")
    assert files == render_prices([AAPL, KO], {AAPL: closes("10", "11", "12")})


def test_rendered_prices_round_to_eight_places_and_read_back() -> None:
    files = render_prices([AAPL], {AAPL: closes("300.123456789", "51")})
    rows = read(files["AAPL.csv"])
    assert list(rows[0]) == list(BAR_COLUMNS)
    assert [r["close"] for r in rows] == ["300.12345679", "51"]
    assert rows[0]["time"] == "2026-01-01T21:00:00Z"
    assert read(files["summary.csv"])[0][LAST_CLOSE] == "51"
