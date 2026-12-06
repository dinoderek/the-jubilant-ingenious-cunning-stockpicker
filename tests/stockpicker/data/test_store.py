from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.records import append_csv_rows, read_csv
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Bar
from stockpicker.data.adjust import Adjustment
from stockpicker.data.store import ACTION_COLUMNS, BAR_COLUMNS, MarketStore, Quote, Written
from tests.stockpicker.data.fakes import (
    AAPL,
    CLOSE_01,
    CLOSE_02,
    CLOSE_27,
    CLOSE_30,
    KO,
    MSFT,
    OPEN_30,
    bar,
    dividend,
    history,
    split,
)

HOUR = timedelta(hours=1)


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    return MarketStore(DataDir(tmp_path).ensure())


def closes(bars: list[Bar]) -> list[tuple[datetime, Decimal | int]]:
    """Each bar's close time and close; typed to compare with whole-number literals."""
    return [(b.event_time, b.close) for b in bars]


def test_bars_are_stored_raw_with_their_fetch_time(store: MarketStore) -> None:
    fetched = CLOSE_30 + HOUR
    assert store.write({AAPL: history(bar(CLOSE_30, "10.5"))}, fetched, "fake") == Written(1, 0)
    (row,) = read_csv(store.data.partition_path("bars", fetched))
    assert list(row) == list(BAR_COLUMNS)
    assert row == {
        "symbol": "AAPL",
        "event_time": "2026-11-30T21:00:00Z",
        "fetch_time": "2026-11-30T22:00:00Z",
        "open": "10.5",
        "high": "10.5",
        "low": "10.5",
        "close": "10.5",
        "volume": "1000",
        "source": "fake",
    }
    (only,) = store.bars(AAPL, fetched)
    assert (only.event_time, only.fetch_time, only.close) == (CLOSE_30, fetched, Decimal("10.5"))


def test_an_as_of_query_excludes_records_whose_event_time_is_after_t(store: MarketStore) -> None:
    # Records fetched before T whose event time is after T, as a future-dated row from
    # another writer would arrive: written straight to the partition files.
    fetched = format_instant(CLOSE_30 + HOUR)
    row = {"symbol": "AAPL", "fetch_time": fetched, "source": "f"}
    prices = {"open": "11", "high": "11", "low": "11", "close": "11", "volume": "1"}
    append_csv_rows(
        store.data.partition_path("bars", CLOSE_30),
        BAR_COLUMNS,
        [
            {**row, **prices, "event_time": format_instant(CLOSE_30), "close": "10", "low": "10"},
            {**row, **prices, "event_time": format_instant(CLOSE_01)},
        ],
    )
    append_csv_rows(
        store.data.partition_path("actions", CLOSE_30),
        ACTION_COLUMNS,
        [{**row, "kind": "split", "event_time": format_instant(CLOSE_02), "value": "2"}],
    )
    as_of = CLOSE_01 - HOUR
    assert closes(store.bars(AAPL, as_of)) == [(CLOSE_30, 10)]
    assert store.actions(AAPL, as_of) == []
    view = store.snapshot([AAPL], as_of, current=None)
    assert view.prices.prices == {AAPL: Decimal(10)}  # neither the later bar nor the split
    # A split announced ahead is known from its ex-time on.
    assert store.actions(AAPL, CLOSE_02) == [split(CLOSE_02, "2")]


def test_an_as_of_query_excludes_bars_whose_fetch_time_is_after_t(store: MarketStore) -> None:
    store.write({AAPL: history(bar(CLOSE_30, "10"))}, CLOSE_30 + HOUR, "f")
    store.write({AAPL: history(bar(CLOSE_01, "11"))}, CLOSE_01 + 3 * HOUR, "f")
    # The 1 December bar closed before T but was fetched after it.
    assert closes(store.bars(AAPL, CLOSE_01 + 2 * HOUR)) == [(CLOSE_30, 10)]
    assert closes(store.bars(AAPL, CLOSE_01 + 3 * HOUR)) == [(CLOSE_30, 10), (CLOSE_01, 11)]


def test_a_bar_revised_by_a_later_fetch_shows_the_version_known_at_t(store: MarketStore) -> None:
    first, second = CLOSE_30 + HOUR, CLOSE_30 + 5 * HOUR
    store.write({AAPL: history(bar(CLOSE_30, "10"))}, first, "f")
    store.write({AAPL: history(bar(CLOSE_30, "10.2"))}, second, "f")
    assert closes(store.bars(AAPL, second - HOUR)) == [(CLOSE_30, 10)]
    assert closes(store.bars(AAPL, second)) == [(CLOSE_30, Decimal("10.2"))]
    assert store.bars(AAPL, second)[0].fetch_time == second


def test_a_repeat_write_of_the_same_values_appends_nothing(store: MarketStore) -> None:
    batch = {AAPL: history(bar(CLOSE_30, "10"), actions=[split(OPEN_30, "2")])}
    assert store.write(batch, CLOSE_30 + HOUR, "f") == Written(1, 1)
    assert store.write(batch, CLOSE_30 + 2 * HOUR, "f") == Written(0, 0)
    # The first fetch is still when the bar became known.
    assert store.bars(AAPL, CLOSE_30 + 2 * HOUR)[0].fetch_time == CLOSE_30 + HOUR


def test_a_value_that_returns_after_a_revision_is_stored_again(store: MarketStore) -> None:
    for hours, close in ((1, "10"), (2, "11"), (3, "10")):
        store.write({AAPL: history(bar(CLOSE_30, close))}, CLOSE_30 + hours * HOUR, "f")
    assert closes(store.bars(AAPL, CLOSE_30 + 3 * HOUR)) == [(CLOSE_30, 10)]
    assert len(list(read_csv(store.data.partition_path("bars", CLOSE_30)))) == 3


def test_a_bar_that_closes_after_its_fetch_is_not_stored(store: MarketStore) -> None:
    written = store.write({AAPL: history(bar(CLOSE_01, "10"))}, CLOSE_01 - HOUR, "f")
    assert written == Written(0, 0)
    assert store.bars(AAPL, CLOSE_02) == []


def test_split_and_dividend_records_are_stored_and_read_as_of_t(store: MarketStore) -> None:
    fetched = CLOSE_30 + HOUR
    batch = {AAPL: history(actions=[split(OPEN_30, "4"), dividend(CLOSE_27 - HOUR, "0.25")])}
    assert store.write(batch, fetched, "f") == Written(0, 2)
    (row, _) = read_csv(store.data.partition_path("actions", fetched))
    assert list(row) == list(ACTION_COLUMNS)
    assert row["kind"] == "split"
    assert store.actions(AAPL, fetched) == [dividend(CLOSE_27 - HOUR, "0.25"), split(OPEN_30, "4")]
    assert store.actions(AAPL, fetched - timedelta(microseconds=1)) == []


def test_adjustment_on_read_uses_only_splits_known_at_t(store: MarketStore) -> None:
    store.write({AAPL: history(bar(CLOSE_27, "400"))}, CLOSE_27 + HOUR, "f")
    store.write(
        {AAPL: history(bar(CLOSE_30, "101"), actions=[split(OPEN_30, "4")])}, CLOSE_30 + HOUR, "f"
    )
    before = store.bars(AAPL, CLOSE_27 + HOUR, Adjustment.SPLITS)
    after = store.bars(AAPL, CLOSE_30 + HOUR, Adjustment.SPLITS)
    assert closes(before) == [(CLOSE_27, 400)]
    assert closes(after) == [(CLOSE_27, 100), (CLOSE_30, 101)]
    assert closes(store.bars(AAPL, CLOSE_30 + HOUR)) == [(CLOSE_27, 400), (CLOSE_30, 101)]


def test_the_snapshot_picks_the_latest_price_per_symbol_as_of_t(store: MarketStore) -> None:
    store.write(
        {
            AAPL: history(bar(CLOSE_30, "10"), bar(CLOSE_01, "11")),
            MSFT: history(bar(CLOSE_30, "20")),
        },
        CLOSE_01 + HOUR,
        "f",
    )
    store.write({AAPL: history(bar(CLOSE_02, "12"))}, CLOSE_02 + HOUR, "f")
    view = store.snapshot([AAPL, MSFT, KO], CLOSE_02 + HOUR, current=None)
    assert view.prices.as_of == CLOSE_02 + HOUR
    assert view.prices.prices == {AAPL: Decimal(12), MSFT: Decimal(20)}
    assert view.quotes[MSFT] == Quote(Decimal(20), CLOSE_30, CLOSE_01 + HOUR)
    assert view.missing == {KO}
    assert view.stale == frozenset()
    earlier = store.snapshot([AAPL], CLOSE_02 + HOUR - timedelta(microseconds=1), current=None)
    assert earlier.prices.prices == {AAPL: Decimal(11)}


def test_a_snapshot_flags_a_symbol_whose_latest_bar_is_older_than_current(
    store: MarketStore,
) -> None:
    store.write(
        {AAPL: history(bar(CLOSE_02, "12")), MSFT: history(bar(CLOSE_30, "20"))},
        CLOSE_02 + HOUR,
        "f",
    )
    view = store.snapshot([AAPL, MSFT], CLOSE_02 + HOUR, current=CLOSE_02)
    assert view.stale == {MSFT}
    assert view.prices.prices[MSFT] == Decimal(20)  # stale, yet still priced
    assert view.quotes[MSFT].event_time == CLOSE_30


def test_a_snapshot_prices_a_bar_before_a_split_on_the_post_split_basis(
    store: MarketStore,
) -> None:
    store.write({AAPL: history(bar(CLOSE_27, "400"))}, CLOSE_27 + HOUR, "f")
    store.write({AAPL: history(actions=[split(OPEN_30, "4")])}, OPEN_30, "f")
    view = store.snapshot([AAPL], OPEN_30 + HOUR, current=None)
    assert view.prices.prices == {AAPL: Decimal(100)}
    assert store.snapshot([AAPL], OPEN_30 - HOUR, current=None).prices.prices == {AAPL: 400}


def test_latest_event_times_ignore_fetch_time(store: MarketStore) -> None:
    store.write({AAPL: history(bar(CLOSE_30, "10"), bar(CLOSE_01, "11"))}, CLOSE_02, "f")
    assert store.latest_event_times([AAPL, MSFT]) == {AAPL: CLOSE_01, MSFT: None}


def test_reads_see_records_written_by_another_store(store: MarketStore) -> None:
    assert store.bars(AAPL, CLOSE_02) == []
    MarketStore(store.data).write({AAPL: history(bar(CLOSE_30, "10"))}, CLOSE_30 + HOUR, "f")
    assert closes(store.bars(AAPL, CLOSE_02)) == [(CLOSE_30, 10)]


def test_a_snapshot_price_after_a_split_is_rounded_to_eight_places(store: MarketStore) -> None:
    store.write({AAPL: history(bar(CLOSE_27, "100"))}, CLOSE_27 + HOUR, "f")
    store.write({AAPL: history(actions=[split(OPEN_30, "3")])}, OPEN_30, "f")
    view = store.snapshot([AAPL], OPEN_30 + HOUR, current=None)
    assert view.prices.prices == {AAPL: Decimal("33.33333333")}
    assert view.quotes[AAPL].price == Decimal("33.33333333")


def test_ignoring_fetch_time_a_read_sees_bars_and_actions_fetched_after_the_instant(
    store: MarketStore,
) -> None:
    store.write({AAPL: history(bar(CLOSE_27, "400"), bar(CLOSE_30, "101"))}, CLOSE_30 + HOUR, "f")
    store.write({AAPL: history(bar(CLOSE_30, "102"), actions=[split(OPEN_30, "4")])}, CLOSE_02, "f")
    as_of = CLOSE_30 + HOUR
    assert closes(store.bars(AAPL, as_of)) == [(CLOSE_27, 400), (CLOSE_30, 101)]
    assert closes(store.bars(AAPL, as_of, ignore_fetch_time=True)) == [
        (CLOSE_27, 400),
        (CLOSE_30, 102),
    ]
    # Its split took effect at the open, before the instant, so it adjusts the earlier bar.
    adjusted = store.bars(AAPL, as_of, Adjustment.SPLITS, ignore_fetch_time=True)
    assert closes(adjusted) == [(CLOSE_27, 100), (CLOSE_30, 102)]
    # Event time still bounds the read.
    assert closes(store.bars(AAPL, CLOSE_27 + HOUR, ignore_fetch_time=True)) == [(CLOSE_27, 400)]
