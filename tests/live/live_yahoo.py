"""Live: the Yahoo source against real Yahoo. Run with `./dev test live-yahoo`."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.config import CaptureSettings
from stockpicker.core.datadir import DataDir
from stockpicker.core.records import read_jsonl
from stockpicker.core.timeutil import utc_now
from stockpicker.core.types import Symbol
from stockpicker.data.adjust import Adjustment
from stockpicker.data.capture import Capture, Pacing, latest_close
from stockpicker.data.source import ActionKind, CorporateAction
from stockpicker.data.store import MarketStore
from stockpicker.data.yahoo import YahooSource

AAPL = Symbol("AAPL")
MSFT = Symbol("MSFT")
NOWHERE = Symbol("QZQZQZ")  # a well-formed symbol no exchange lists
SPLIT_START = datetime(2020, 8, 1, tzinfo=UTC)
# Apple split four for one from the open of 2020-08-31; its last pre-split close, on
# 2020-08-28, was 499.23; the dividend going ex on 2020-08-07 was 0.82 a share.
SPLIT_OPEN = datetime(2020, 8, 31, 13, 30, tzinfo=UTC)
LAST_PRESPLIT_CLOSE = datetime(2020, 8, 28, 20, tzinfo=UTC)
DIVIDEND_OPEN = datetime(2020, 8, 7, 13, 30, tzinfo=UTC)


@pytest.fixture(scope="module")
def calendar() -> TradingCalendar:
    return TradingCalendar("XNYS", start=SPLIT_START - timedelta(days=7))


def test_bars_are_completed_sessions_with_valid_prices(calendar: TradingCalendar) -> None:
    now = utc_now()
    fetched = YahooSource(calendar).fetch([AAPL, MSFT], now - timedelta(days=10))
    closes = {s.close for s in calendar.sessions_closing_after(now - timedelta(days=11))}
    for symbol in (AAPL, MSFT):
        bars = fetched[symbol].bars
        assert len(bars) >= 3
        assert all(bar.event_time in closes and bar.event_time <= now for bar in bars)
        assert all(bar.low <= bar.close <= bar.high and bar.volume > 0 for bar in bars)
        assert fetched[symbol].rejected == 0


def test_split_and_dividend_records_come_back_raw(
    calendar: TradingCalendar, tmp_path: Path
) -> None:
    history = YahooSource(calendar).fetch([AAPL], SPLIT_START)[AAPL]
    assert CorporateAction(ActionKind.SPLIT, SPLIT_OPEN, Decimal(4)) in history.actions
    assert CorporateAction(ActionKind.DIVIDEND, DIVIDEND_OPEN, Decimal("0.82")) in history.actions
    store = MarketStore(DataDir(tmp_path).ensure())
    store.write({AAPL: history}, utc_now(), "yahoo")
    raw = {bar.event_time: bar for bar in store.bars(AAPL, utc_now())}
    assert raw[LAST_PRESPLIT_CLOSE].close == Decimal("499.23")
    adjusted = {bar.event_time: bar for bar in store.bars(AAPL, utc_now(), Adjustment.SPLITS)}
    assert adjusted[LAST_PRESPLIT_CLOSE].close == Decimal("124.8075")


def test_a_symbol_yahoo_does_not_list_is_retried_then_reported(
    calendar: TradingCalendar, tmp_path: Path
) -> None:
    data = DataDir(tmp_path).ensure()
    store = MarketStore(data)
    settings = CaptureSettings(retries=1, backoff=timedelta(0), lookback=timedelta(days=10))
    start = utc_now() - timedelta(days=10)
    report = Capture(YahooSource(calendar), store, calendar, settings, Pacing()).run(
        [AAPL, NOWHERE], start
    )
    assert report.expected == latest_close(calendar, report.finished)
    assert report.missing == (NOWHERE,)
    assert report.attempts == 2
    assert report.written.bars >= 3
    records = list(read_jsonl(data.partition_path("captures", report.finished)))
    assert records[-1]["missing"] == [NOWHERE]


def test_a_recent_session_has_an_opening_price_inside_its_range(calendar: TradingCalendar) -> None:
    now = utc_now()
    source = YahooSource(calendar)
    session = [
        s for s in calendar.sessions_closing_after(now - timedelta(days=10)) if s.close < now
    ][-1]
    opens = source.opening_prices([AAPL, MSFT, NOWHERE], session.open)
    assert set(opens) == {AAPL, MSFT}
    fetched = source.fetch([AAPL, MSFT], session.open)
    for symbol in (AAPL, MSFT):
        (bar,) = [b for b in fetched[symbol].bars if b.event_time == session.close]
        assert bar.low <= opens[symbol] <= bar.high
    assert source.opening_prices([AAPL], now + timedelta(days=1)) == {}


def test_a_large_cap_title_has_earnings_dates_reported_and_scheduled(
    calendar: TradingCalendar,
) -> None:
    now = utc_now()
    dates = YahooSource(calendar).earnings_dates([AAPL, NOWHERE])
    assert set(dates) == {AAPL}
    found = dates[AAPL]
    assert list(found) == sorted(found)
    assert len(found) >= 4
    assert all(when.tzinfo == UTC for when in found)
    reported = [when for when in found if when <= now]
    assert now - max(reported) < timedelta(days=130)
