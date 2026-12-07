"""The workspace's price files: bars as of the tick, split-adjusted, and their statistics."""

import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Bar, PriceSnapshot, Symbol
from stockpicker.data.store import MarketStore
from stockpicker.pickers.pricefiles import (
    BAR_COLUMNS,
    HISTORY_BARS,
    LAST_CLOSE,
    STATISTICS,
    SUMMARY_COLUMNS,
    render_prices,
    summary_row,
    write_prices,
)
from tests.stockpicker.data.fakes import AAPL, KO, MSFT, bar, history, split

START = datetime(2026, 1, 1, 21, tzinfo=UTC)


def closes(*prices: str) -> list[Bar]:
    return [
        Bar(AAPL, START + timedelta(days=i), START + timedelta(days=i), p, p, p, p, 10)
        for i, p in enumerate(Decimal(x) for x in prices)
    ]


def read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_statistics_need_enough_bars() -> None:
    row = summary_row(AAPL, closes("10", "11"), Decimal("11"))
    assert list(row) == list(SUMMARY_COLUMNS)
    assert row["price"] == "11"
    assert (row["bars"], row["return_1"]) == ("2", "0.1")
    assert all(row[name] == "" for name in STATISTICS if name != "return_1")
    empty = summary_row(KO, [], None)
    assert empty == {**dict.fromkeys(SUMMARY_COLUMNS, ""), "symbol": "KO", "bars": "0"}


def test_statistics_over_a_long_history() -> None:
    prices = [str(100 + i) for i in range(70)]  # 100 to 169, rising by 1
    row = summary_row(AAPL, closes(*prices), Decimal("169"))
    assert row["return_1"] == "0.005952"  # 169 / 168 - 1
    assert row["return_5"] == "0.030488"  # 169 / 164 - 1
    assert row["return_60"] == "0.550459"  # 169 / 109 - 1
    assert row["sma_20"] == "159.5"
    assert row["sma_50"] == "144.5"
    assert (row["high_60"], row["low_60"]) == ("169", "110")
    assert Decimal(row["volatility_20"]) > 0
    flat = summary_row(AAPL, closes(*["5"] * 30), Decimal("5"))
    assert (flat["volatility_20"], flat["return_20"]) == ("0", "0")


def test_price_files_hold_each_symbol_as_of_the_snapshot_on_its_share_basis(
    tmp_path: Path,
) -> None:
    store = MarketStore(DataDir(tmp_path / "data").ensure())
    days = [START + timedelta(days=i) for i in range(4)]
    known = history(
        *(bar(d, p) for d, p in zip(days, ("100", "102", "51"), strict=False)),
        actions=(split(days[2] - timedelta(hours=6), "2"),),
    )
    store.write({AAPL: known, MSFT: history(bar(days[0], "300.123456789"))}, days[2], "fake")
    store.write({AAPL: history(bar(days[3], "52"))}, days[3], "fake")
    snapshot = PriceSnapshot(days[2], {AAPL: Decimal("51"), MSFT: Decimal("300.12345679")})
    write_prices(tmp_path / "prices", store, (AAPL, MSFT, Symbol("KO")), snapshot)
    assert sorted(p.name for p in (tmp_path / "prices").iterdir()) == [
        "AAPL.csv",
        "MSFT.csv",
        "summary.csv",
    ]
    rows = read(tmp_path / "prices" / "AAPL.csv")
    assert list(rows[0]) == list(BAR_COLUMNS)
    # The bar after the snapshot is left out; those before the split are halved.
    assert [r["close"] for r in rows] == ["50", "51", "51"]
    assert rows[0]["time"] == "2026-01-01T21:00:00Z"
    assert rows[0]["volume"] == "2000"
    assert read(tmp_path / "prices" / "MSFT.csv")[0]["close"] == "300.12345679"
    summary = read(tmp_path / "prices" / "summary.csv")
    assert [(r["symbol"], r["price"], r["bars"]) for r in summary] == [
        ("AAPL", "51", "3"),
        ("MSFT", "300.12345679", "1"),
        ("KO", "", "0"),
    ]
    assert summary[0]["return_1"] == "0"
    assert summary[0]["price_time"] == "2026-01-03T21:00:00Z"


def test_only_the_latest_bars_are_written(tmp_path: Path) -> None:
    store = MarketStore(DataDir(tmp_path / "data").ensure())
    count = HISTORY_BARS + 5
    days = [START + timedelta(days=i) for i in range(count)]
    store.write({AAPL: history(*(bar(d, "10") for d in days))}, days[-1], "fake")
    write_prices(tmp_path / "p", store, (AAPL,), PriceSnapshot(days[-1], {AAPL: Decimal(10)}))
    rows = read(tmp_path / "p" / "AAPL.csv")
    assert len(rows) == HISTORY_BARS
    assert rows[-1]["time"] == "2026-09-22T21:00:00Z"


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


def test_written_prices_are_rendered_ones_with_a_price_column(tmp_path: Path) -> None:
    store = MarketStore(DataDir(tmp_path / "data").ensure())
    at = START + timedelta(days=5)
    store.write({AAPL: history(bar(START, "10"), bar(START + timedelta(days=1), "11"))}, at, "x")
    write_prices(tmp_path / "out", store, [AAPL], PriceSnapshot(at, {AAPL: Decimal("11")}))
    written = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / "out").iterdir()}
    assert sorted(written) == ["AAPL.csv", "summary.csv"]
    assert written["summary.csv"].splitlines()[0].startswith("symbol,price,price_time,bars,")
