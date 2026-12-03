from datetime import datetime, timedelta
from decimal import Decimal

from stockpicker.core.types import Bar
from stockpicker.data.adjust import Adjustment, adjust, split_ratio
from tests.stockpicker.data.fakes import (
    AAPL,
    CLOSE_01,
    CLOSE_02,
    CLOSE_25,
    CLOSE_27,
    CLOSE_30,
    OPEN_30,
    dividend,
    split,
)

OPEN_01 = OPEN_30 + timedelta(days=1)


def stored(event_time: datetime, low: str, close: str, high: str, volume: int) -> Bar:
    return Bar(
        AAPL,
        event_time,
        event_time + timedelta(hours=1),
        Decimal(low),
        Decimal(high),
        Decimal(low),
        Decimal(close),
        volume,
    )


RAW = [
    stored(CLOSE_25, "396", "400", "404", 1000),
    stored(CLOSE_27, "398", "400", "408", 2000),
    stored(CLOSE_30, "99", "100", "101", 8000),  # after a four-for-one split at its open
    stored(CLOSE_01, "100", "102", "103", 9000),
]
FOUR_FOR_ONE = split(OPEN_30, "4")


def test_raw_reads_are_the_stored_bars_in_order() -> None:
    assert adjust(list(reversed(RAW)), [FOUR_FOR_ONE], Adjustment.RAW) == RAW


def test_split_adjustment_divides_prices_and_multiplies_volumes_before_the_split() -> None:
    adjusted = adjust(RAW, [FOUR_FOR_ONE], Adjustment.SPLITS)
    assert [b.close for b in adjusted] == [100, 100, 100, 102]
    first, second = adjusted[:2]
    assert [first.open, first.high, first.low] == [99, 101, 99]
    assert [second.open, second.high, second.low] == [Decimal("99.5"), 102, Decimal("99.5")]
    assert [b.volume for b in adjusted] == [4000, 8000, 8000, 9000]
    assert adjusted[2:] == RAW[2:]
    assert [b.fetch_time for b in adjusted] == [b.fetch_time for b in RAW]


def test_adjusting_leaves_the_raw_bars_unchanged() -> None:
    before = list(RAW)
    adjust(RAW, [FOUR_FOR_ONE, dividend(CLOSE_27 + timedelta(hours=18), "1")], Adjustment.TOTAL)
    assert before == RAW
    assert RAW[0].close == Decimal(400)


def test_splits_compound() -> None:
    adjusted = adjust(RAW, [FOUR_FOR_ONE, split(OPEN_01, "2")], Adjustment.SPLITS)
    assert [b.close for b in adjusted] == [50, 50, 50, 102]
    assert split_ratio(RAW[0], [FOUR_FOR_ONE, split(OPEN_01, "2")]) == 8


def test_a_dividend_scales_earlier_bars_by_one_minus_its_yield() -> None:
    # Ex on 1 December: the close before is 100, so earlier bars scale by 0.99.
    adjusted = adjust(RAW, [dividend(OPEN_01, "1")], Adjustment.TOTAL)
    assert [b.close for b in adjusted] == [396, 396, 99, 102]
    assert [b.volume for b in adjusted] == [1000, 2000, 8000, 9000]


def test_a_total_return_read_across_a_split_and_a_dividend() -> None:
    # A raw 4 dividend ex on 27 November, before the split: 1% of the prior raw close.
    actions = [FOUR_FOR_ONE, dividend(CLOSE_27 - timedelta(hours=7), "4")]
    adjusted = adjust(RAW, actions, Adjustment.TOTAL)
    assert [b.close for b in adjusted] == [99, 100, 100, 102]
    assert adjust(RAW, actions, Adjustment.SPLITS)[0].close == 100


def test_a_dividend_with_no_earlier_bar_or_above_the_price_is_left_out() -> None:
    first = dividend(CLOSE_25 - timedelta(hours=7), "1")
    absurd = dividend(OPEN_01, "500")
    assert adjust(RAW, [first, absurd], Adjustment.TOTAL) == RAW


def test_actions_after_every_bar_change_nothing_but_the_basis() -> None:
    later = split(CLOSE_02, "2")
    assert [b.close for b in adjust(RAW[2:], [later], Adjustment.SPLITS)] == [50, 51]
