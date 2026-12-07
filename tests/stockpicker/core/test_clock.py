from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.clock import BeforeOpenCadence, Clock, ClockError
from stockpicker.core.types import Tick

WINDOW = timedelta(hours=4)
HOUR = timedelta(hours=1)


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture(scope="module")
def nyse() -> TradingCalendar:
    return TradingCalendar("XNYS", utc(2026, 1, 1), utc(2026, 12, 31))


def clock_of(nyse: TradingCalendar, start: datetime) -> Clock:
    return Clock(nyse, BeforeOpenCadence(HOUR), WINDOW, start)


def test_the_next_due_is_the_following_tick(nyse: TradingCalendar) -> None:
    due = clock_of(nyse, utc(2026, 11, 24)).due(utc(2026, 12, 1, 12))
    assert [d.tick.next_due for d in due] == [d2.tick.as_of for d2 in due[1:]] + [
        utc(2026, 12, 1, 13, 30)
    ]


def test_sequence_numbers_are_contiguous_from_one(nyse: TradingCalendar) -> None:
    due = clock_of(nyse, utc(2026, 11, 2)).due(utc(2026, 12, 10))
    assert [d.tick.sequence for d in due] == list(range(1, len(due) + 1))


def test_nothing_is_due_before_the_first_tick(nyse: TradingCalendar) -> None:
    assert clock_of(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 24, 13, 29)) == []


def test_ticks_begin_at_the_first_instant_on_or_after_the_start(nyse: TradingCalendar) -> None:
    due = clock_of(nyse, utc(2026, 11, 24, 13, 30)).due(utc(2026, 11, 24, 13, 30))
    assert [d.tick.as_of for d in due] == [utc(2026, 11, 24, 13, 30)]
    later = clock_of(nyse, utc(2026, 11, 24, 13, 31)).due(utc(2026, 11, 25, 13, 30))
    assert [d.tick.as_of for d in later] == [utc(2026, 11, 25, 13, 30)]


def test_a_tick_past_its_decision_window_is_skipped_and_one_inside_is_not(
    nyse: TradingCalendar,
) -> None:
    clock = clock_of(nyse, utc(2026, 11, 24))
    inside = clock.due(utc(2026, 11, 24, 13, 30) + WINDOW)
    assert [d.skipped for d in inside] == [False]
    past = clock.due(utc(2026, 11, 24, 13, 30) + WINDOW + timedelta(seconds=1))
    assert [d.skipped for d in past] == [True]


def test_a_missed_tick_is_reported_skipped_while_the_current_one_is_due(
    nyse: TradingCalendar,
) -> None:
    due = clock_of(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 25, 14))
    assert [(d.tick.sequence, d.skipped) for d in due] == [(1, True), (2, False)]


def test_skipped_ticks_are_never_backfilled_when_resuming_from_the_last_tick(
    nyse: TradingCalendar,
) -> None:
    clock = clock_of(nyse, utc(2026, 11, 24))
    first = clock.due(utc(2026, 11, 24, 13, 40))
    assert [d.skipped for d in first] == [False]
    resumed = clock.due(utc(2026, 11, 30, 14), last=first[-1].tick)
    assert [d.tick.sequence for d in resumed] == [2, 3, 4]
    assert [d.skipped for d in resumed] == [True, True, False]
    assert clock.due(utc(2026, 11, 30, 14), last=resumed[-1].tick) == []


def test_resuming_matches_a_single_pass(nyse: TradingCalendar) -> None:
    clock = clock_of(nyse, utc(2026, 11, 2))
    whole = clock.due(utc(2026, 11, 30, 16))
    half = clock.due(utc(2026, 11, 17, 16))
    rest = clock.due(utc(2026, 11, 30, 16), last=half[-1].tick)
    assert [d.tick for d in half + rest] == [d.tick for d in whole]


def test_a_calendar_that_ends_before_the_next_tick_is_an_error() -> None:
    short = TradingCalendar("XNYS", utc(2026, 1, 1), utc(2026, 1, 9))
    clock = Clock(short, BeforeOpenCadence(HOUR), WINDOW, utc(2026, 1, 8))
    with pytest.raises(ClockError, match="calendar ends"):
        clock.due(utc(2026, 1, 20))


def test_a_start_before_the_calendar_begins_is_an_error(nyse: TradingCalendar) -> None:
    with pytest.raises(ClockError, match="before the span the calendar covers"):
        clock_of(nyse, utc(2025, 6, 1))
    assert clock_of(nyse, nyse.covers_from).due(utc(2026, 1, 2, 14, 30))


@pytest.mark.parametrize(
    "start",
    [
        utc(2026, 11, 28, 12),
        utc(2026, 11, 30, 12),
        utc(2026, 11, 26, 12),
    ],  # weekend, before the tick, holiday
)
def test_a_calendar_and_clock_opened_from_the_same_start_agree(start: datetime) -> None:
    calendar = TradingCalendar("XNYS", start, utc(2026, 12, 31))
    clock = Clock(calendar, BeforeOpenCadence(HOUR), WINDOW, start)
    due = clock.due(utc(2026, 11, 30, 13, 40))
    expected = [utc(2026, 11, 30, 13, 30)]
    if start.day == 26:
        expected.insert(0, utc(2026, 11, 27, 13, 30))  # the session after the holiday
    assert [d.tick.as_of for d in due] == expected


def test_a_start_after_the_calendar_ends_is_an_error(nyse: TradingCalendar) -> None:
    clock = clock_of(nyse, utc(2027, 3, 1))
    with pytest.raises(ClockError, match="calendar ends"):
        clock.due(utc(2027, 6, 1))


def test_due_requires_utc_times(nyse: TradingCalendar) -> None:
    with pytest.raises(ValueError, match="UTC"):
        clock_of(nyse, utc(2026, 11, 24)).due(datetime(2026, 12, 1))
    with pytest.raises(ValueError, match="UTC"):
        clock_of(nyse, datetime(2026, 11, 24))


def test_a_non_positive_decision_window_is_rejected(nyse: TradingCalendar) -> None:
    with pytest.raises(ValueError, match="decision window"):
        Clock(nyse, BeforeOpenCadence(HOUR), timedelta(0), utc(2026, 11, 24))


def test_a_tick_value_from_the_clock_is_a_tick(nyse: TradingCalendar) -> None:
    (due,) = clock_of(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 24, 14))
    assert isinstance(due.tick, Tick)


def before_open_clock(calendar: TradingCalendar, start: datetime) -> Clock:
    return Clock(calendar, BeforeOpenCadence(timedelta(hours=1)), WINDOW, start)


def test_before_open_cadence_ticks_at_0830_new_york_across_daylight_saving(
    nyse: TradingCalendar,
) -> None:
    due = before_open_clock(nyse, utc(2026, 3, 5)).due(utc(2026, 3, 10, 13))
    new_york = [d.tick.as_of.astimezone(ZoneInfo("America/New_York")) for d in due]
    assert [(t.month, t.day, t.hour, t.minute) for t in new_york] == [
        (3, 5, 8, 30),
        (3, 6, 8, 30),
        (3, 9, 8, 30),  # the weekend skipped; daylight saving began on the 8th
        (3, 10, 8, 30),
    ]
    assert [d.tick.as_of.hour for d in due] == [13, 13, 12, 12]


def test_before_open_cadence_skips_a_holiday_and_ticks_once_per_session(
    nyse: TradingCalendar,
) -> None:
    due = before_open_clock(nyse, utc(2026, 11, 25)).due(utc(2026, 12, 1))
    assert [d.tick.as_of for d in due] == [
        utc(2026, 11, 25, 13, 30),
        utc(2026, 11, 27, 13, 30),  # Thanksgiving skipped; the early close keeps its open
        utc(2026, 11, 30, 13, 30),
    ]
    assert due[-1].tick.next_due == utc(2026, 12, 1, 13, 30)


def test_before_open_cadence_follows_a_late_open() -> None:
    # Seoul opens at 09:00, but at 10:00 on the year's first session (2 January).
    seoul = TradingCalendar("XKRX", utc(2025, 12, 29), utc(2026, 1, 31))
    due = before_open_clock(seoul, utc(2025, 12, 29)).due(utc(2026, 1, 6))
    assert [d.tick.as_of for d in due] == [
        utc(2025, 12, 29, 23),  # 08:00 in Seoul on the 30th; the 31st is a holiday
        utc(2026, 1, 2, 0),  # 09:00 in Seoul: one hour before the late open
        utc(2026, 1, 4, 23),
        utc(2026, 1, 5, 23),
    ]


@pytest.mark.parametrize("before_open", [timedelta(seconds=-1), timedelta(days=1)])
def test_before_open_cadence_bounds_its_lead(before_open: timedelta) -> None:
    with pytest.raises(ValueError, match="before_open"):
        BeforeOpenCadence(before_open)
