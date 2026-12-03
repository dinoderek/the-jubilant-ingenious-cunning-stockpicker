"""The exchange calendar.

Only this module imports `exchange_calendars`, which ships no type
information: the stubs in `typings/exchange_calendars/` declare the part used
here. Sessions leave this module as instants (open and close), never as
calendar dates.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import exchange_calendars as xcals
from exchange_calendars import ExchangeCalendar

from stockpicker.core.timeutil import require_utc

if TYPE_CHECKING:
    from exchange_calendars import Timestamp


_MARGIN = timedelta(days=2)


def calendar_names() -> frozenset[str]:
    """Every exchange calendar name the library knows, aliases included."""
    return frozenset(xcals.get_calendar_names(include_aliases=True))


@dataclass(frozen=True)
class Session:
    """One trading session: when it opens and when it closes (early closes included)."""

    open: datetime
    close: datetime


class TradingCalendar:
    """An exchange calendar over a bounded span of time."""

    def __init__(self, name: str, start: datetime | None = None, end: datetime | None = None):
        """Opens `name`, covering every session that closes after `start` and every one
        through `end`'s date. With no bounds the library's default span (about 20 years
        back to a year ahead) applies. A name the library does not know raises ValueError."""
        if name not in calendar_names():
            raise ValueError(f"unknown exchange calendar {name!r}")
        bounds: dict[str, str] = {}
        if start is not None:
            # Two days early: a session's UTC close can fall a day after its label.
            bounds["start"] = (require_utc(start, "start") - _MARGIN).date().isoformat()
        if end is not None:
            bounds["end"] = require_utc(end, "end").date().isoformat()
        self.name = name
        try:
            self._calendar: ExchangeCalendar = xcals.get_calendar(name, **bounds)
        except ValueError as error:
            raise ValueError(f"calendar {name!r} cannot cover {bounds}: {error}") from error
        self.covers_from: datetime = start if start is not None else self.first_open
        """Every session closing after this instant is known; earlier ones may not be."""

    @property
    def first_open(self) -> datetime:
        """When the first session the calendar holds opens."""
        return self._session(self._calendar.first_session).open

    def sessions_closing_after(self, instant: datetime) -> Iterator[Session]:
        """Every session whose close is after the instant, in order, to the calendar's end."""
        require_utc(instant, "instant")
        label = self._first_label(instant.astimezone(UTC).date() - timedelta(days=1))
        while label is not None:
            session = self._session(label)
            if session.close > instant:
                yield session
            label = self._following(label)

    def _first_label(self, day: date) -> Timestamp | None:
        first = self._calendar.first_session.date()
        last = self._calendar.last_session.date()
        if day > last:
            return None
        return self._calendar.date_to_session(max(day, first).isoformat(), direction="next")

    def _following(self, label: Timestamp) -> Timestamp | None:
        if label >= self._calendar.last_session:
            return None
        return self._calendar.next_session(label)

    def _session(self, label: Timestamp) -> Session:
        return Session(
            open=self._calendar.session_open(label).to_pydatetime(),
            close=self._calendar.session_close(label).to_pydatetime(),
        )
