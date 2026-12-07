from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.config import CaptureSettings
from stockpicker.core.datadir import DataDir
from stockpicker.core.records import read_jsonl
from stockpicker.data.capture import Capture, Pacing, capture_universe, default_start, latest_close
from stockpicker.data.store import MarketStore, Written
from stockpicker.universe.definition import load_universe
from stockpicker.universe.membership import UniverseError
from tests.stockpicker.data.fakes import (
    AAPL,
    CLOSE_01,
    CLOSE_02,
    CLOSE_24,
    CLOSE_25,
    CLOSE_27,
    CLOSE_30,
    KO,
    MSFT,
    FakeSource,
    FakeTime,
    bar,
    history,
)
from tests.stockpicker.runner.simulated import write_universe

START = datetime(2026, 11, 20, tzinfo=UTC)
NOW = CLOSE_02 + timedelta(minutes=15)
SETTINGS = CaptureSettings(retries=2, backoff=timedelta(seconds=30), lookback=timedelta(days=7))
HISTORIES = {
    symbol: history(bar(CLOSE_30, "10"), bar(CLOSE_01, "11"), bar(CLOSE_02, "12"))
    for symbol in (AAPL, MSFT, KO)
}


@pytest.fixture(scope="module")
def calendar() -> TradingCalendar:
    return TradingCalendar("XNYS", start=START - timedelta(days=7))


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    return MarketStore(DataDir(tmp_path).ensure())


def capture(
    source: FakeSource,
    store: MarketStore,
    calendar: TradingCalendar,
    clock: FakeTime,
    settings: CaptureSettings = SETTINGS,
) -> Capture:
    return Capture(source, store, calendar, settings, Pacing(clock.now, clock.sleep))


def test_latest_close_is_the_last_session_closed_by_the_instant(
    calendar: TradingCalendar,
) -> None:
    assert latest_close(calendar, CLOSE_02) == CLOSE_02
    assert latest_close(calendar, CLOSE_02 - timedelta(microseconds=1)) == CLOSE_01
    # Thanksgiving: the early close on the 27th follows the 25th.
    assert latest_close(calendar, datetime(2026, 11, 27, 12, tzinfo=UTC)) == CLOSE_25
    assert latest_close(calendar, CLOSE_30 - timedelta(hours=1)) == CLOSE_27


def test_latest_close_is_none_before_the_calendar_covers_any_session() -> None:
    late = TradingCalendar("XNYS", start=CLOSE_01)
    assert latest_close(late, CLOSE_01) is None


def test_a_complete_batch_is_stored_with_its_fetch_time_and_reported(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    clock = FakeTime(NOW)
    source = FakeSource(HISTORIES)
    report = capture(source, store, calendar, clock).run([AAPL, MSFT, KO], START)
    assert report.attempts == 1
    assert report.missing == ()
    assert report.expected == CLOSE_02
    assert report.written == Written(9, 0)
    assert clock.sleeps == []
    assert all(b.fetch_time == NOW for b in store.bars(AAPL, NOW))
    (record,) = read_jsonl(store.data.partition_path("captures", NOW))
    assert record == {
        "source": "fake",
        "start": "2026-11-20T00:00:00Z",
        "finished": "2026-12-02T21:15:00Z",
        "symbols": ["AAPL", "MSFT", "KO"],
        "attempts": 1,
        "expected": "2026-12-02T21:00:00Z",
        "missing": [],
        "bars_written": 9,
        "actions_written": 0,
        "rejected": 0,
        "answered": ["AAPL", "MSFT", "KO"],
    }


def test_dropped_symbols_are_retried_with_a_doubling_backoff_then_reported(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    clock = FakeTime(NOW)
    source = FakeSource(HISTORIES, drops=[{MSFT, KO}, {KO}, {KO}])
    report = capture(source, store, calendar, clock).run([AAPL, MSFT, KO], START)
    assert [symbols for symbols, _ in source.calls] == [[AAPL, MSFT, KO], [MSFT, KO], [KO]]
    assert clock.sleeps == [30.0, 60.0]
    assert report.attempts == 3
    assert report.missing == (KO,)
    assert report.answered == (AAPL, MSFT)
    assert report.written == Written(6, 0)
    (record,) = read_jsonl(store.data.partition_path("captures", NOW))
    assert record["missing"] == ["KO"]


def test_a_symbol_missing_only_its_latest_bar_counts_as_missing(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    lagging = {**HISTORIES, KO: history(bar(CLOSE_30, "10"), bar(CLOSE_01, "11"))}
    clock = FakeTime(NOW)
    report = capture(FakeSource(lagging), store, calendar, clock).run([AAPL, KO], START)
    assert report.missing == (KO,)
    assert report.answered == (AAPL, KO)  # answered, though without its latest bar
    assert report.attempts == 3
    assert report.written == Written(5, 0)  # KO's two bars are written once, not per retry


def test_a_failed_fetch_counts_every_symbol_missing_and_is_retried(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    clock = FakeTime(NOW)
    source = FakeSource(HISTORIES, fail=[0])
    report = capture(source, store, calendar, clock).run([AAPL, MSFT], START)
    assert report.attempts == 2
    assert report.missing == ()
    assert clock.sleeps == [30.0]


def test_no_retries_reports_after_one_attempt(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    clock = FakeTime(NOW)
    once = CaptureSettings(retries=0, backoff=timedelta(seconds=30), lookback=timedelta(days=7))
    report = capture(FakeSource(HISTORIES, drops=[{KO}]), store, calendar, clock, once).run(
        [AAPL, KO], START
    )
    assert (report.attempts, report.missing, clock.sleeps) == (1, (KO,), [])


def test_nothing_is_missing_when_no_session_closed_in_the_window(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    clock = FakeTime(NOW)
    report = capture(FakeSource({}), store, calendar, clock).run([AAPL], CLOSE_02 + timedelta(1))
    assert (report.expected, report.missing, report.attempts) == (None, (), 1)


def test_a_repeat_capture_is_safe(calendar: TradingCalendar, store: MarketStore) -> None:
    clock = FakeTime(NOW)
    capture(FakeSource(HISTORIES), store, calendar, clock).run([AAPL, MSFT], START)
    clock.current = NOW + timedelta(hours=1)
    again = capture(FakeSource(HISTORIES), store, calendar, clock).run([AAPL, MSFT], START)
    assert again.written == Written(0, 0)
    assert again.missing == ()
    assert len(store.bars(AAPL, clock.current)) == 3


def test_a_backfill_from_an_earlier_start_adds_the_older_bars(
    calendar: TradingCalendar, store: MarketStore
) -> None:
    full = {AAPL: history(bar(CLOSE_24, "8"), bar(CLOSE_25, "9"), *HISTORIES[AAPL].bars)}
    clock = FakeTime(NOW)
    capture(FakeSource(full), store, calendar, clock).run([AAPL], CLOSE_30)
    assert len(store.bars(AAPL, NOW)) == 3
    clock.current = NOW + timedelta(hours=1)
    report = capture(FakeSource(full), store, calendar, clock).run([AAPL], START)
    assert report.written == Written(2, 0)
    assert [b.close for b in store.bars(AAPL, clock.current)] == [8, 9, 10, 11, 12]


def test_the_default_start_resumes_from_the_oldest_latest_bar(store: MarketStore) -> None:
    week = timedelta(days=7)
    assert default_start(store, [AAPL, MSFT], NOW, week) == NOW - week
    store.write({AAPL: history(bar(CLOSE_02, "1")), MSFT: history(bar(CLOSE_30, "1"))}, NOW, "f")
    assert default_start(store, [AAPL, MSFT], NOW, week) == CLOSE_30
    assert default_start(store, [AAPL], NOW, week) == CLOSE_02
    # A symbol with no bars yet counts as the lookback; a longer gap is filled whole.
    assert default_start(store, [AAPL, KO], NOW, week) == NOW - week
    assert default_start(store, [MSFT, KO], NOW, timedelta(days=1)) == CLOSE_30
    assert default_start(store, [], NOW, week) == NOW - week


def test_capture_universe_starts_from_the_default_or_a_given_start(
    tmp_path: Path, store: MarketStore
) -> None:
    universe = load_universe(
        write_universe(tmp_path, members={"AAPL": "", "MSFT": "", "KO": "2026-11-01T00:00:00Z"})
    )
    clock = FakeTime(NOW)
    calendars: list[TradingCalendar] = []

    def source(calendar: TradingCalendar) -> FakeSource:
        calendars.append(calendar)
        return FakeSource(HISTORIES)

    pacing = Pacing(clock.now, clock.sleep)
    report = capture_universe(universe, store, source, pacing)
    assert report.symbols == (AAPL, MSFT)  # the members as of now: KO has left
    assert report.start == NOW - universe.capture.lookback
    assert calendars[0].covers_from == report.start - timedelta(days=7)
    assert report.missing == ()
    again = capture_universe(universe, store, source, pacing, START)
    assert again.start == START
    assert calendars[1].covers_from == START - timedelta(days=7)


def test_capture_universe_before_its_membership_is_valid_is_refused(
    tmp_path: Path, store: MarketStore
) -> None:
    universe = load_universe(write_universe(tmp_path))
    clock = FakeTime(datetime(2026, 9, 1, tzinfo=UTC))
    with pytest.raises(UniverseError):
        capture_universe(
            universe, store, lambda _: FakeSource(HISTORIES), Pacing(clock.now, clock.sleep)
        )
