from datetime import UTC, datetime, timedelta

import pytest

from stockpicker.core.calendar import Session, TradingCalendar
from stockpicker.core.clock import (
    Clock,
    ClockError,
    IntervalCadence,
    SessionCadence,
)
from stockpicker.core.types import Tick

WINDOW = timedelta(hours=4)


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture(scope="module")
def nyse() -> TradingCalendar:
    return TradingCalendar("XNYS", utc(2026, 1, 1), utc(2026, 12, 31))


def session_clock(nyse: TradingCalendar, start: datetime) -> Clock:
    return Clock(nyse, SessionCadence(timedelta(minutes=15)), WINDOW, start)


def interval_clock(nyse: TradingCalendar, start: datetime) -> Clock:
    return Clock(nyse, IntervalCadence(timedelta(minutes=5)), timedelta(minutes=2), start)


def test_session_cadence_ticks_after_each_close_across_a_holiday_and_weekend(
    nyse: TradingCalendar,
) -> None:
    due = session_clock(nyse, utc(2026, 11, 24)).due(utc(2026, 12, 1, 12))
    assert [d.tick.as_of for d in due] == [
        utc(2026, 11, 24, 21, 15),
        utc(2026, 11, 25, 21, 15),
        utc(2026, 11, 27, 18, 15),  # Thanksgiving skipped; the day after closes early
        utc(2026, 11, 30, 21, 15),  # the weekend skipped
    ]


def test_session_cadence_next_due_is_the_following_tick(nyse: TradingCalendar) -> None:
    due = session_clock(nyse, utc(2026, 11, 24)).due(utc(2026, 12, 1, 12))
    assert [d.tick.next_due for d in due] == [d2.tick.as_of for d2 in due[1:]] + [
        utc(2026, 12, 1, 21, 15)
    ]


def test_sequence_numbers_are_contiguous_from_one(nyse: TradingCalendar) -> None:
    due = session_clock(nyse, utc(2026, 11, 2)).due(utc(2026, 12, 10))
    assert [d.tick.sequence for d in due] == list(range(1, len(due) + 1))


def test_interval_cadence_ticks_every_five_minutes_through_each_session(
    nyse: TradingCalendar,
) -> None:
    due = interval_clock(nyse, utc(2026, 11, 25)).due(utc(2026, 11, 30, 14, 40))
    times = [d.tick.as_of for d in due]
    assert times[0] == utc(2026, 11, 25, 14, 35)  # five minutes after the open
    assert times[77] == utc(2026, 11, 25, 21, 0)  # the close: 78 ticks in a full session
    assert times[78] == utc(2026, 11, 27, 14, 35)  # no ticks on the holiday
    assert times[78 + 41] == utc(2026, 11, 27, 18, 0)  # the early close: 42 ticks
    assert times[78 + 42] == utc(2026, 11, 30, 14, 35)  # no ticks over the weekend
    assert times[-1] == utc(2026, 11, 30, 14, 40)
    assert len(times) == 78 + 42 + 2


def test_interval_cadence_has_contiguous_sequences_and_correct_next_due(
    nyse: TradingCalendar,
) -> None:
    due = interval_clock(nyse, utc(2026, 11, 27)).due(utc(2026, 11, 30, 15))
    assert [d.tick.sequence for d in due] == list(range(1, len(due) + 1))
    gaps = {
        d.tick.next_due - d.tick.as_of for d in due if d.tick.as_of.date() == d.tick.next_due.date()
    }
    assert gaps == {timedelta(minutes=5)}
    last_of_friday = next(d for d in due if d.tick.as_of == utc(2026, 11, 27, 18, 0))
    assert last_of_friday.tick.next_due == utc(2026, 11, 30, 14, 35)


def test_the_same_clock_serves_both_cadences_with_only_the_cadence_changed(
    nyse: TradingCalendar,
) -> None:
    for cadence in (SessionCadence(timedelta(minutes=15)), IntervalCadence(timedelta(minutes=5))):
        clock = Clock(nyse, cadence, WINDOW, utc(2026, 11, 2))
        due = clock.due(utc(2026, 11, 9))
        assert [d.tick.sequence for d in due] == list(range(1, len(due) + 1))
        assert not clock.due(due[-1].tick.as_of, last=due[-2].tick)[0].skipped


def test_nothing_is_due_before_the_first_tick(nyse: TradingCalendar) -> None:
    assert session_clock(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 24, 21, 14)) == []


def test_ticks_begin_at_the_first_instant_on_or_after_the_start(nyse: TradingCalendar) -> None:
    due = session_clock(nyse, utc(2026, 11, 24, 21, 15)).due(utc(2026, 11, 24, 21, 15))
    assert [d.tick.as_of for d in due] == [utc(2026, 11, 24, 21, 15)]
    later = session_clock(nyse, utc(2026, 11, 24, 21, 16)).due(utc(2026, 11, 25, 21, 15))
    assert [d.tick.as_of for d in later] == [utc(2026, 11, 25, 21, 15)]


def test_a_tick_past_its_decision_window_is_skipped_and_one_inside_is_not(
    nyse: TradingCalendar,
) -> None:
    clock = session_clock(nyse, utc(2026, 11, 24))
    inside = clock.due(utc(2026, 11, 24, 21, 15) + WINDOW)
    assert [d.skipped for d in inside] == [False]
    past = clock.due(utc(2026, 11, 24, 21, 15) + WINDOW + timedelta(seconds=1))
    assert [d.skipped for d in past] == [True]


def test_a_missed_tick_is_reported_skipped_while_the_current_one_is_due(
    nyse: TradingCalendar,
) -> None:
    due = session_clock(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 25, 22))
    assert [(d.tick.sequence, d.skipped) for d in due] == [(1, True), (2, False)]


def test_skipped_ticks_are_never_backfilled_when_resuming_from_the_last_tick(
    nyse: TradingCalendar,
) -> None:
    clock = session_clock(nyse, utc(2026, 11, 24))
    first = clock.due(utc(2026, 11, 24, 21, 20))
    assert [d.skipped for d in first] == [False]
    resumed = clock.due(utc(2026, 11, 30, 22), last=first[-1].tick)
    assert [d.tick.sequence for d in resumed] == [2, 3, 4]
    assert [d.skipped for d in resumed] == [True, True, False]
    assert clock.due(utc(2026, 11, 30, 22), last=resumed[-1].tick) == []


def test_resuming_matches_a_single_pass(nyse: TradingCalendar) -> None:
    clock = interval_clock(nyse, utc(2026, 11, 25))
    whole = clock.due(utc(2026, 11, 30, 16))
    half = clock.due(utc(2026, 11, 27, 16))
    rest = clock.due(utc(2026, 11, 30, 16), last=half[-1].tick)
    assert [d.tick for d in half + rest] == [d.tick for d in whole]


def test_a_calendar_that_ends_before_the_next_tick_is_an_error() -> None:
    short = TradingCalendar("XNYS", utc(2026, 1, 1), utc(2026, 1, 9))
    clock = Clock(short, SessionCadence(timedelta(0)), WINDOW, utc(2026, 1, 8))
    with pytest.raises(ClockError, match="calendar ends"):
        clock.due(utc(2026, 1, 20))


def test_a_start_before_the_calendar_begins_is_an_error(nyse: TradingCalendar) -> None:
    with pytest.raises(ClockError, match="before the span the calendar covers"):
        session_clock(nyse, utc(2025, 6, 1))
    assert session_clock(nyse, nyse.covers_from).due(utc(2026, 1, 2, 21, 15))


@pytest.mark.parametrize(
    "start",
    [
        utc(2026, 11, 28, 12),
        utc(2026, 11, 30, 12),
        utc(2026, 11, 26, 12),
    ],  # weekend, pre-open, holiday
)
def test_a_calendar_and_clock_opened_from_the_same_start_agree(start: datetime) -> None:
    calendar = TradingCalendar("XNYS", start, utc(2026, 12, 31))
    clock = Clock(calendar, SessionCadence(timedelta(minutes=15)), WINDOW, start)
    due = clock.due(utc(2026, 11, 30, 21, 20))
    expected = [utc(2026, 11, 30, 21, 15)]
    if start.day == 26:
        expected.insert(0, utc(2026, 11, 27, 18, 15))  # the early close after the holiday
    assert [d.tick.as_of for d in due] == expected


def test_a_start_after_the_calendar_ends_is_an_error(nyse: TradingCalendar) -> None:
    clock = session_clock(nyse, utc(2027, 3, 1))
    with pytest.raises(ClockError, match="calendar ends"):
        clock.due(utc(2027, 6, 1))


def test_due_requires_utc_times(nyse: TradingCalendar) -> None:
    with pytest.raises(ValueError, match="UTC"):
        session_clock(nyse, utc(2026, 11, 24)).due(datetime(2026, 12, 1))
    with pytest.raises(ValueError, match="UTC"):
        session_clock(nyse, datetime(2026, 11, 24))


def test_a_non_positive_decision_window_is_rejected(nyse: TradingCalendar) -> None:
    with pytest.raises(ValueError, match="decision window"):
        Clock(nyse, SessionCadence(timedelta(0)), timedelta(0), utc(2026, 11, 24))


@pytest.mark.parametrize("after_close", [timedelta(seconds=-1), timedelta(days=1)])
def test_session_cadence_bounds_its_delay(after_close: timedelta) -> None:
    with pytest.raises(ValueError, match="after_close"):
        SessionCadence(after_close)


@pytest.mark.parametrize("every", [timedelta(0), timedelta(days=1)])
def test_interval_cadence_must_be_positive_and_under_a_day(every: timedelta) -> None:
    with pytest.raises(ValueError, match="every must be positive and under one day"):
        IntervalCadence(every)


def test_an_interval_longer_than_a_session_ticks_at_most_once_a_session() -> None:
    session = Session(open=utc(2026, 11, 24, 14, 30), close=utc(2026, 11, 24, 21))
    assert list(IntervalCadence(timedelta(hours=7)).instants(session)) == []
    assert list(IntervalCadence(timedelta(hours=6, minutes=30)).instants(session)) == [
        utc(2026, 11, 24, 21)
    ]


def test_a_tick_value_from_the_clock_is_a_tick(nyse: TradingCalendar) -> None:
    (due,) = session_clock(nyse, utc(2026, 11, 24)).due(utc(2026, 11, 24, 22))
    assert isinstance(due.tick, Tick)
