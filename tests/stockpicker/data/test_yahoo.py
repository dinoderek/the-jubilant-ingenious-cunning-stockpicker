import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import ClassVar
from zoneinfo import ZoneInfo

import pytest
from yfinance.exceptions import YFException

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.types import Symbol
from stockpicker.data import yahoo
from stockpicker.data.source import ActionKind, CorporateAction, RawBar
from stockpicker.data.yahoo import Row, YahooSource
from tests.stockpicker.data.fakes import AAPL, CLOSE_01, CLOSE_02, CLOSE_27, CLOSE_30, OPEN_30

NEW_YORK = ZoneInfo("America/New_York")
START = datetime(2026, 11, 27, tzinfo=UTC)
NOW = CLOSE_02 + timedelta(minutes=15)
NAN = math.nan


def label(day: int, month: int = 11) -> datetime:
    """How Yahoo labels a daily bar: midnight in New York on the session's date."""
    return datetime(2026, month, day, tzinfo=NEW_YORK)


def row(close: float, *, dividend: float = 0.0, ratio: float = 0.0) -> Mapping[str, float]:
    return {
        "Open": close,
        "High": close + 1,
        "Low": close - 1,
        "Close": close,
        "Adj Close": close,
        "Volume": 1000.0,
        "Dividends": dividend,
        "Stock Splits": ratio,
    }


# Yahoo serves history adjusted for a four-for-one split from the 30th's open:
# the 27th's raw close was 400, its volume 250, its 0.4 dividend raw 1.6.
ROWS: list[Row] = [
    (label(27), {**row(100.0, dividend=0.4), "Volume": 1000.0}),
    (label(30), row(101.0, ratio=4.0)),
    (label(1, 12), row(102.0)),
    (label(2, 12), row(103.0)),
    (label(3, 12), row(104.0)),  # still trading at NOW
]


@pytest.fixture(scope="module")
def calendar() -> TradingCalendar:
    return TradingCalendar("XNYS", start=START - timedelta(days=7))


def source(calendar: TradingCalendar, rows: list[Row]) -> YahooSource:
    return YahooSource(calendar, now=lambda: NOW, history=lambda symbol, start: rows)


def test_rows_become_raw_bars_at_their_session_close(calendar: TradingCalendar) -> None:
    fetched = source(calendar, ROWS).fetch([AAPL], START)[AAPL]
    assert [b.event_time for b in fetched.bars] == [CLOSE_27, CLOSE_30, CLOSE_01, CLOSE_02]
    assert fetched.bars[0] == RawBar(
        CLOSE_27, Decimal(400), Decimal(404), Decimal(396), Decimal(400), 250
    )
    assert [b.close for b in fetched.bars[1:]] == [101, 102, 103]
    assert fetched.rejected == 0


def test_splits_and_dividends_come_back_raw_at_the_ex_date_open(
    calendar: TradingCalendar,
) -> None:
    fetched = source(calendar, ROWS).fetch([AAPL], START)[AAPL]
    open_27 = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
    assert fetched.actions == (
        CorporateAction(ActionKind.SPLIT, OPEN_30, Decimal(4)),
        CorporateAction(ActionKind.DIVIDEND, open_27, Decimal("1.6")),
    )


def test_the_window_starts_at_the_first_close_at_or_after_the_start(
    calendar: TradingCalendar,
) -> None:
    fetched = source(calendar, ROWS).fetch([AAPL], CLOSE_30)[AAPL]
    assert [b.event_time for b in fetched.bars] == [CLOSE_30, CLOSE_01, CLOSE_02]
    assert [a.kind for a in fetched.actions] == [ActionKind.SPLIT]
    assert fetched.bars[0].close == 101


def test_invalid_rows_are_rejected_and_action_only_rows_are_not_bars(
    calendar: TradingCalendar,
) -> None:
    rows: list[Row] = [
        (label(27), {**row(100.0), "Low": 101.0}),  # a low above the close
        (label(26), row(100.0)),  # Thanksgiving: no session that day
        (label(30), {**row(100.0), "Volume": NAN}),
        (label(1, 12), {**row(NAN, dividend=0.5)}),
        (label(2, 12), row(103.0)),
    ]
    fetched = source(calendar, rows).fetch([AAPL], START)[AAPL]
    assert [b.event_time for b in fetched.bars] == [CLOSE_02]
    assert fetched.rejected == 3
    assert [a.kind for a in fetched.actions] == [ActionKind.DIVIDEND]


def test_a_symbol_with_no_rows_is_absent(calendar: TradingCalendar) -> None:
    assert source(calendar, []).fetch([AAPL], START) == {}


class FakeFrame:
    def __init__(self, rows: list[Row]):
        self.rows = rows

    def to_dict(self, orient: str) -> dict[object, Mapping[str, float]]:
        assert orient == "index"
        return {FakeTimestamp(when): values for when, values in self.rows}


class FakeTimestamp:
    def __init__(self, when: datetime):
        self.when = when

    def to_pydatetime(self) -> datetime:
        return self.when


class FakeTicker:
    asked: ClassVar[list[tuple[str, dict[str, object]]]] = []
    raises: ClassVar[Exception | None] = None

    def __init__(self, symbol: str):
        self.symbol = symbol

    def history(self, **options: object) -> FakeFrame:
        FakeTicker.asked.append((self.symbol, options))
        if FakeTicker.raises:
            raise FakeTicker.raises
        return FakeFrame(ROWS[:1])


def test_yahoo_history_asks_for_unadjusted_daily_rows_from_a_day_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeTicker)
    FakeTicker.asked, FakeTicker.raises = [], None
    assert yahoo.yahoo_history(Symbol("AAPL"), START) == ROWS[:1]
    assert FakeTicker.asked == [
        (
            "AAPL",
            {
                "start": START - timedelta(days=1),
                "interval": "1d",
                "actions": True,
                "auto_adjust": False,
            },
        )
    ]


@pytest.mark.parametrize("error", [OSError("reset"), YFException("rate limited")])
def test_a_failed_request_gives_no_rows(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeTicker)
    FakeTicker.asked, FakeTicker.raises = [], error
    assert yahoo.yahoo_history(Symbol("AAPL"), START) == []


def test_a_dividend_refetched_after_a_split_rebuilds_its_stored_amount(
    calendar: TradingCalendar,
) -> None:
    # Yahoo serves a 0.82 dividend as 0.82 / 3 after a three-for-one split; rounding only
    # after multiplying back gives 0.82 again, not 0.819999.
    rows: list[Row] = [
        (label(27), row(100.0, dividend=0.82 / 3)),
        (label(30), row(101.0, ratio=3.0)),
    ]
    fetched = source(calendar, rows).fetch([AAPL], START)[AAPL]
    assert fetched.actions[1] == CorporateAction(
        ActionKind.DIVIDEND, datetime(2026, 11, 27, 14, 30, tzinfo=UTC), Decimal("0.82")
    )
