from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from stockpicker.core.timeutil import (
    format_duration,
    format_instant,
    parse_duration,
    parse_instant,
    require_utc,
    utc_now,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5m", timedelta(minutes=5)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("7d", timedelta(days=7)),
        ("2w1d", timedelta(days=15)),
        ("0s", timedelta(0)),
        ("90s", timedelta(seconds=90)),
    ],
)
def test_durations_parse_as_timedeltas(text: str, expected: timedelta) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize(
    "text", ["", "5", "m", "-5m", "5 minutes", "1.5h", "5M", "30m1h", "1h1h", "5m "]
)
def test_bad_durations_are_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="duration"):
        parse_duration(text)


@pytest.mark.parametrize("text", ["5m", "1h30m", "6d", "0s", "1w", "2d3h4m5s"])
def test_durations_round_trip(text: str) -> None:
    assert format_duration(parse_duration(text)) == text


def test_format_duration_normalises_and_rejects_what_it_cannot_spell() -> None:
    assert format_duration(timedelta(seconds=3600)) == "1h"
    assert format_duration(timedelta(days=7)) == "1w"
    for bad in (timedelta(seconds=-1), timedelta(milliseconds=1500)):
        with pytest.raises(ValueError, match="cannot format"):
            format_duration(bad)


def test_instants_round_trip_through_text() -> None:
    instant = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
    assert format_instant(instant) == "2026-12-03T21:15:00Z"
    assert parse_instant("2026-12-03T21:15:00Z") == instant


def test_instants_in_other_zones_are_rewritten_in_utc() -> None:
    eastern = datetime(2026, 12, 3, 16, 15, tzinfo=timezone(timedelta(hours=-5)))
    with pytest.raises(ValueError, match="UTC"):
        format_instant(eastern)
    assert format_instant(eastern.astimezone(UTC)) == "2026-12-03T21:15:00Z"


@pytest.mark.parametrize("text", ["2026-12-03T21:15:00", "2026-12-03T21:15:00+00:00", "nope Z"])
def test_parse_instant_requires_a_z_suffix_and_valid_time(text: str) -> None:
    with pytest.raises(ValueError, match="instant"):
        parse_instant(text)


def test_require_utc_rejects_naive_and_offset_times() -> None:
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        require_utc(datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="what"):
        require_utc(datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1))), "what")


def test_utc_now_is_aware_utc() -> None:
    assert require_utc(utc_now())


def test_an_enormous_duration_is_out_of_range() -> None:
    with pytest.raises(ValueError, match="out of range"):
        parse_duration("99999999999d")


def test_a_zone_at_offset_zero_only_in_winter_is_not_utc() -> None:
    london = ZoneInfo("Europe/London")
    for month in (1, 7):
        with pytest.raises(ValueError, match="UTC"):
            require_utc(datetime(2026, month, 1, tzinfo=london))
    assert require_utc(datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC")))
    assert require_utc(datetime(2026, 1, 1, tzinfo=timezone(timedelta(0))))
