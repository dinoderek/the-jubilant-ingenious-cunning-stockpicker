from datetime import UTC, datetime, timedelta

import pytest

from stockpicker.core.calendar import TradingCalendar, calendar_names


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def nyse() -> TradingCalendar:
    return TradingCalendar("XNYS", utc(2026, 1, 1), utc(2026, 12, 31))


def test_known_calendars_include_the_nyse() -> None:
    assert "XNYS" in calendar_names()


def test_bounds_the_library_cannot_hold_are_a_value_error() -> None:
    with pytest.raises(ValueError, match="cannot cover"):
        TradingCalendar("XNYS", end=utc(2300, 1, 1))


def test_an_unknown_calendar_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown exchange calendar"):
        TradingCalendar("NOPE")


def test_sessions_are_instants_and_skip_weekends_and_holidays(nyse: TradingCalendar) -> None:
    sessions = nyse.sessions_closing_after(utc(2026, 11, 25, 22))
    first, second, third = (next(sessions) for _ in range(3))
    # Thanksgiving (Thursday the 26th) and the weekend have no session.
    assert first.close == utc(2026, 11, 27, 18)  # early close at 13:00 New York
    assert first.open == utc(2026, 11, 27, 14, 30)
    assert second.close == utc(2026, 11, 30, 21)
    assert third.close == utc(2026, 12, 1, 21)


def test_a_session_closing_exactly_at_the_instant_is_not_after_it(nyse: TradingCalendar) -> None:
    closes = [s.close for s in nyse.sessions_closing_after(utc(2026, 11, 30, 21))]
    assert closes[0] == utc(2026, 12, 1, 21)


def test_a_session_still_open_is_after_the_instant(nyse: TradingCalendar) -> None:
    first = next(nyse.sessions_closing_after(utc(2026, 11, 30, 15)))
    assert first.close == utc(2026, 11, 30, 21)


def test_sessions_run_to_the_end_of_the_calendar_and_stop(nyse: TradingCalendar) -> None:
    sessions = list(nyse.sessions_closing_after(utc(2026, 12, 29)))
    assert [s.close.day for s in sessions] == [29, 30, 31]
    assert not list(nyse.sessions_closing_after(utc(2027, 6, 1)))


def test_an_instant_before_the_calendar_starts_from_its_first_session(
    nyse: TradingCalendar,
) -> None:
    first = next(nyse.sessions_closing_after(utc(2020, 1, 1)))
    assert first.open == utc(2025, 12, 30, 14, 30)


def test_sessions_are_timezone_aware_utc(nyse: TradingCalendar) -> None:
    session = next(nyse.sessions_closing_after(utc(2026, 6, 1)))
    assert session.open.utcoffset() == timedelta(0)
    assert session.close.utcoffset() == timedelta(0)
    # Summer time: 16:00 New York is 20:00 UTC.
    assert session.close.hour == 20


def test_the_default_span_opens_without_bounds() -> None:
    """The library's default span reaches about twenty years back and a year ahead."""
    calendar = TradingCalendar("XNYS")
    assert calendar.covers_from == calendar.first_open
    assert next(calendar.sessions_closing_after(calendar.first_open))


def test_a_bounded_calendar_covers_from_its_start(nyse: TradingCalendar) -> None:
    assert nyse.covers_from == utc(2026, 1, 1)
    assert nyse.first_open == utc(2025, 12, 30, 14, 30)  # held from two days early
