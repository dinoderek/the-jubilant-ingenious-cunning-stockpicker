"""Instants and durations.

An instant is a timezone-aware UTC `datetime`; a duration is a `timedelta`.
Config and records spell them as text: instants as `2026-12-03T21:15:00Z`,
durations as one or more `<number><unit>` parts (`5m`, `1h30m`, `7d`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_UNITS = {
    "w": timedelta(weeks=1),
    "d": timedelta(days=1),
    "h": timedelta(hours=1),
    "m": timedelta(minutes=1),
    "s": timedelta(seconds=1),
}
_DURATION = re.compile(r"(?:\d+[wdhms])+")
_PART = re.compile(r"(\d+)([wdhms])")


def utc_now() -> datetime:
    """The current instant."""
    return datetime.now(UTC)


def require_utc(instant: datetime, what: str = "timestamp") -> datetime:
    """Returns the instant if it is timezone-aware UTC; raises ValueError otherwise.

    A zone that is only at offset zero for part of the year, such as Europe/London,
    is not UTC and is refused all year.
    """
    zone = instant.tzinfo
    if zone is None or instant.utcoffset() != timedelta(0) or zone.tzname(instant) != "UTC":
        raise ValueError(f"{what} must be a timezone-aware UTC datetime, got {instant!r}")
    return instant


def format_instant(instant: datetime) -> str:
    """The instant as ISO 8601 UTC text with a `Z` suffix, to the second or finer."""
    return require_utc(instant).astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_instant(text: str) -> datetime:
    """Parses `format_instant` text; the offset is required and must be UTC."""
    if not text.endswith("Z"):
        raise ValueError(f"instant must end in Z (UTC), got {text!r}")
    try:
        return require_utc(datetime.fromisoformat(text))
    except ValueError as error:
        raise ValueError(f"not an ISO 8601 UTC instant: {text!r}") from error


def parse_duration(text: str) -> timedelta:
    """Parses `5m`, `1h30m`, `7d`: whole numbers with w, d, h, m or s units, largest first."""
    if not _DURATION.fullmatch(text):
        raise ValueError(f'expected a duration like "5m", "1h30m" or "7d", got {text!r}')
    parts = _PART.findall(text)
    units = [unit for _, unit in parts]
    if len(set(units)) != len(units) or units != sorted(units, key=list(_UNITS).index):
        raise ValueError(f"duration units must be distinct and largest first, got {text!r}")
    try:
        return sum((int(number) * _UNITS[unit] for number, unit in parts), timedelta(0))
    except OverflowError as error:
        raise ValueError(f"duration out of range: {text!r}") from error


def format_duration(duration: timedelta) -> str:
    """The shortest `parse_duration` text for a whole-second, non-negative duration."""
    seconds = int(duration.total_seconds())
    if seconds < 0 or duration != timedelta(seconds=seconds):
        raise ValueError(f"cannot format {duration!r}: need whole, non-negative seconds")
    if seconds == 0:
        return "0s"
    text = ""
    for unit, size in _UNITS.items():
        count, seconds = divmod(seconds, int(size.total_seconds()))
        if count:
            text += f"{count}{unit}"
    return text
