"""The clock: ticks from a cadence and an exchange calendar.

A tick is a sequence number plus an as-of instant. The clock never reads the
wall clock: callers pass `now`, so a fake clock is just another `now`. Ticks
are numbered contiguously from 1, counting skipped ones; a tick whose decision
window has passed is reported as skipped and never backfilled.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from stockpicker.core.calendar import Session, TradingCalendar
from stockpicker.core.timeutil import require_utc
from stockpicker.core.types import Tick


@dataclass(frozen=True)
class SessionCadence:
    """One tick per trading session, a duration after its close."""

    after_close: timedelta

    def __post_init__(self) -> None:
        if not timedelta(0) <= self.after_close < timedelta(days=1):
            raise ValueError("after_close must be at least zero and under one day")

    def instants(self, session: Session) -> Iterator[datetime]:
        """The session's tick instants."""
        yield session.close + self.after_close

    def lookback(self) -> timedelta:
        """How far before an instant a session may close and still tick after it."""
        return self.after_close


@dataclass(frozen=True)
class IntervalCadence:
    """A tick every duration through each trading session, after its open, up to its close.

    A session's midday break, on exchanges that have one, is not skipped.
    """

    every: timedelta

    def __post_init__(self) -> None:
        if not timedelta(0) < self.every < timedelta(days=1):
            raise ValueError("every must be positive and under one day")

    def instants(self, session: Session) -> Iterator[datetime]:
        """The session's tick instants."""
        instant = session.open + self.every
        while instant <= session.close:
            yield instant
            instant += self.every

    def lookback(self) -> timedelta:
        """How far before an instant a session may close and still tick after it."""
        return timedelta(0)


@dataclass(frozen=True)
class BeforeOpenCadence:
    """One tick per trading session, a duration before its open.

    The open is the calendar's, as an instant: it follows daylight saving and any
    late open the calendar holds.
    """

    before_open: timedelta

    def __post_init__(self) -> None:
        if not timedelta(0) <= self.before_open < timedelta(days=1):
            raise ValueError("before_open must be at least zero and under one day")

    def instants(self, session: Session) -> Iterator[datetime]:
        """The session's tick instants."""
        yield session.open - self.before_open

    def lookback(self) -> timedelta:
        """How far before an instant a session may close and still tick after it."""
        return timedelta(0)


Cadence = SessionCadence | IntervalCadence | BeforeOpenCadence


@dataclass(frozen=True)
class DueTick:
    """A tick the clock reports as due, and whether its decision window already passed."""

    tick: Tick
    skipped: bool


class ClockError(Exception):
    """The clock cannot tell when a tick is due."""


class Clock:
    """Reports the ticks due by `now` for a cadence on an exchange calendar."""

    def __init__(
        self,
        calendar: TradingCalendar,
        cadence: Cadence,
        decision_window: timedelta,
        start: datetime,
    ):
        """Ticks begin at the first instant on or after `start`.

        Raises ClockError if `start` is before the span the calendar covers, since the
        ticks there are unknown; a calendar opened with the same start covers it.
        """
        if decision_window <= timedelta(0):
            raise ValueError("the decision window must be positive")
        if require_utc(start, "start") < calendar.covers_from:
            raise ClockError("the start is before the span the calendar covers")
        self._calendar = calendar
        self._cadence = cadence
        self._window = decision_window
        self._start = require_utc(start, "start")

    def due(self, now: datetime, last: Tick | None = None) -> list[DueTick]:
        """Every tick due at `now` after `last` (the last tick already handled), oldest first.

        A tick is skipped when `now` is past its as-of instant plus the decision window.
        Raises ClockError if the calendar ends before the next tick's due time is known.
        """
        require_utc(now, "now")
        instants = self._instants(last.as_of if last else None)
        sequence = last.sequence + 1 if last else 1
        due: list[DueTick] = []
        current = next(instants, None)
        if current is None:
            raise ClockError("the calendar ends before the next tick is due")
        while current <= now:
            following = next(instants, None)
            if following is None:
                raise ClockError("the calendar ends before the next tick is due")
            tick = Tick(sequence, current, following)
            due.append(DueTick(tick, skipped=now > current + self._window))
            sequence, current = sequence + 1, following
        return due

    def _instants(self, after: datetime | None) -> Iterator[datetime]:
        """Tick instants at or after the start, and strictly after `after` if given."""
        # A microsecond of slack: the sessions are a superset, and the filter below is exact.
        horizon = (after or self._start) - self._cadence.lookback() - timedelta.resolution
        for session in self._calendar.sessions_closing_after(horizon):
            for instant in self._cadence.instants(session):
                if instant >= self._start and (after is None or instant > after):
                    yield instant
