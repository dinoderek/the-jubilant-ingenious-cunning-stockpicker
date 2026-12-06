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
from stockpicker.data.source import ActionKind, CorporateAction, RawBar, SourceError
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
def test_a_failed_request_raises(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeTicker)
    FakeTicker.asked, FakeTicker.raises = [], error
    with pytest.raises(SourceError, match="AAPL failed"):
        yahoo.yahoo_history(Symbol("AAPL"), START)


def failing(symbol: Symbol, start: datetime) -> list[Row]:
    raise SourceError("rate limited")


def test_a_capture_fetch_skips_a_symbol_whose_request_failed(calendar: TradingCalendar) -> None:
    assert YahooSource(calendar, now=lambda: NOW, history=failing).fetch([AAPL], START) == {}


def test_a_failed_request_is_not_mistaken_for_a_symbol_with_no_open(
    calendar: TradingCalendar,
) -> None:
    flaky = YahooSource(calendar, now=lambda: NOW, history=failing)
    with pytest.raises(SourceError, match="rate limited"):
        flaky.opening_prices([AAPL], OPEN_30)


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


def opens(calendar: TradingCalendar, rows: list[Row], now: datetime = NOW) -> dict[Symbol, Decimal]:
    yahoo_source = YahooSource(calendar, now=lambda: now, history=lambda symbol, start: rows)
    return yahoo_source.opening_prices([AAPL], OPEN_30)


def test_the_opening_price_is_the_open_of_the_sessions_row(calendar: TradingCalendar) -> None:
    rows: list[Row] = [(label(27), row(100.0)), (label(30), {**row(101.0), "Open": 100.25})]
    assert opens(calendar, rows) == {AAPL: Decimal("100.25")}


def test_an_opening_price_is_as_traded_whatever_splits_came_later(
    calendar: TradingCalendar,
) -> None:
    # Yahoo serves history adjusted for a later two-for-one split: the 30th's open of 50.0
    # was 100 as traded. The split going ex on the 30th itself is not undone.
    rows: list[Row] = [
        (label(30), {**row(51.0), "Open": 50.0}),
        (label(1, 12), {**row(52.0), "Stock Splits": 2.0}),
        (label(2, 12), row(53.0)),
    ]
    assert opens(calendar, rows) == {AAPL: Decimal(100)}
    same_day: list[Row] = [(label(30), {**row(51.0), "Open": 50.0, "Stock Splits": 2.0})]
    assert opens(calendar, same_day) == {AAPL: Decimal(50)}


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [(label(27), row(100.0))],  # no row for the session
        [(label(30), {**row(101.0), "Open": NAN})],
        [(label(30), {**row(101.0), "Open": 0.0})],
        [(label(26), row(100.0))],  # a holiday label names no session
    ],
)
def test_a_symbol_without_an_open_for_the_session_is_absent(
    calendar: TradingCalendar, rows: list[Row]
) -> None:
    assert opens(calendar, rows) == {}


def test_nothing_is_returned_before_the_session_has_opened(calendar: TradingCalendar) -> None:
    asked: list[Symbol] = []

    def fetch(symbol: Symbol, start: datetime) -> list[Row]:
        asked.append(symbol)
        return ROWS

    early = YahooSource(calendar, now=lambda: OPEN_30 - timedelta(seconds=1), history=fetch)
    assert early.opening_prices([AAPL], OPEN_30) == {}
    assert asked == []
    on_time = YahooSource(calendar, now=lambda: OPEN_30, history=fetch)
    assert on_time.opening_prices([AAPL], OPEN_30) == {AAPL: Decimal(101)}


def test_each_symbols_open_is_its_own(calendar: TradingCalendar) -> None:
    by_symbol: dict[Symbol, list[Row]] = {
        AAPL: [(label(30), {**row(101.0), "Open": 100.5})],
        Symbol("KO"): [],
    }
    yahoo_source = YahooSource(
        calendar, now=lambda: NOW, history=lambda symbol, start: by_symbol[symbol]
    )
    assert yahoo_source.opening_prices([AAPL, Symbol("KO")], OPEN_30) == {AAPL: Decimal("100.5")}


def test_earnings_dates_are_each_symbols_sorted_and_a_symbol_with_none_is_absent(
    calendar: TradingCalendar,
) -> None:
    july = datetime(2026, 7, 30, 20, tzinfo=UTC)
    november = datetime(2026, 11, 2, 21, tzinfo=UTC)
    listed = {AAPL: [november, july], Symbol("KO"): []}
    yahoo_source = YahooSource(
        calendar, now=lambda: NOW, history=lambda s, t: [], earnings=lambda s: listed[s]
    )
    assert yahoo_source.earnings_dates([AAPL, Symbol("KO")]) == {AAPL: (july, november)}


class FakeEarningsFrame:
    def __init__(self, dates: list[datetime]):
        self.dates = dates

    def to_dict(self, orient: str) -> dict[object, Mapping[str, float]]:
        assert orient == "index"
        return {FakeTimestamp(when): {"EPS Estimate": 1.0} for when in self.dates}


class FakeEarningsTicker:
    asked: ClassVar[list[tuple[str, dict[str, object]]]] = []
    result: ClassVar[FakeEarningsFrame | None] = None
    raises: ClassVar[Exception | None] = None

    def __init__(self, symbol: str):
        self.symbol = symbol

    def get_earnings_dates(self, **options: object) -> FakeEarningsFrame | None:
        FakeEarningsTicker.asked.append((self.symbol, options))
        if FakeEarningsTicker.raises:
            raise FakeEarningsTicker.raises
        return FakeEarningsTicker.result


def test_yahoo_earnings_converts_new_york_times_to_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeEarningsTicker)
    FakeEarningsTicker.asked, FakeEarningsTicker.raises = [], None
    FakeEarningsTicker.result = FakeEarningsFrame(
        [datetime(2026, 11, 2, 16, tzinfo=NEW_YORK), datetime(2026, 7, 30, 16, tzinfo=NEW_YORK)]
    )
    assert yahoo.yahoo_earnings(AAPL) == [
        datetime(2026, 11, 2, 21, tzinfo=UTC),
        datetime(2026, 7, 30, 20, tzinfo=UTC),
    ]
    assert FakeEarningsTicker.asked == [("AAPL", {"limit": 16})]


@pytest.mark.parametrize("error", [None, OSError("reset"), YFException("rate limited")])
def test_an_unknown_symbol_or_a_failed_request_gives_no_dates(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeEarningsTicker)
    FakeEarningsTicker.asked, FakeEarningsTicker.raises = [], error
    FakeEarningsTicker.result = None
    assert yahoo.yahoo_earnings(AAPL) == []


def test_an_earnings_date_with_no_time_zone_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yfinance.Ticker", FakeEarningsTicker)
    FakeEarningsTicker.raises = None
    FakeEarningsTicker.result = FakeEarningsFrame([datetime.fromisoformat("2026-11-02T16:00:00")])
    with pytest.raises(SourceError, match="no time zone"):
        yahoo.yahoo_earnings(AAPL)
