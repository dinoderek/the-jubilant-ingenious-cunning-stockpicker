"""The company file's minimum bar, and when a company file is rewritten.

A company file meets the bar (`problems` finds nothing) when each of its six
sections (`LIMITS`) cites a kept source within its freshness limit, judged at
the instant the file was assembled for, so a file never expires by age:

- an `age`: the section's newest source is dated no earlier than that long
  before the file's instant;
- `since_earnings`: its newest source is dated no earlier than the day of the
  symbol's latest earnings date at or before the file's instant;
- `optional`: the section may hold no item, having nothing material.

And, judged at the tick: a file assembled before the symbol's latest
earnings date at or before the tick's cutoff is below the bar. The earnings
dates are Yahoo's (`stockpicker.data.earnings.earnings_as_of`); a symbol with
none known is judged on its sections alone.

`trigger` says why a symbol's company file is rewritten at a tick: it has
none, its ticker feed flags it, or the current one is below the bar.
Otherwise the current version is served, whatever its age.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TypeGuard

from stockpicker.core.timeutil import format_instant
from stockpicker.research.citations import Source
from stockpicker.research.products import (
    BALANCE_SHEET,
    BUSINESS,
    COMING_EVENTS,
    DEBATES,
    LATEST_QUARTER,
    MATERIAL_EVENTS,
    Flag,
)

NO_FILE = "the symbol has no company file"


@dataclass(frozen=True)
class Limit:
    """One section of the bar and its freshness limit."""

    section: str
    age: timedelta | None = None
    since_earnings: bool = False
    optional: bool = False


LIMITS = (
    Limit(BUSINESS, age=timedelta(days=400)),
    Limit(LATEST_QUARTER, age=timedelta(days=120), since_earnings=True),
    Limit(BALANCE_SHEET, age=timedelta(days=120), since_earnings=True),
    Limit(COMING_EVENTS, age=timedelta(days=120), since_earnings=True),
    Limit(DEBATES),
    Limit(MATERIAL_EVENTS, optional=True),
)
"""The six sections: the latest annual report; the most recent reported quarter; the
same filing; current as of the file's instant, so no older than that report, which
names the next one; no limit; appended at each rewrite."""


def problems(
    instant: datetime, cited: Mapping[str, Sequence[Source]], earnings: Sequence[datetime]
) -> tuple[str, ...]:
    """Why a company file assembled for `instant`, citing `cited` per section, is below the
    bar, given the earnings dates at or before the cutoff it is judged at; empty if not."""
    found: list[str] = []
    latest = max(earnings, default=None)
    if latest is not None and instant < latest:
        found.append(
            f"it was assembled for {format_instant(instant)}, before the latest earnings"
            f" date {format_instant(latest)}"
        )
    reported = max((e for e in earnings if e <= instant), default=None)
    for limit in LIMITS:
        if limit.section not in cited:
            found.append(f"it has no {limit.section!r} section")
            continue
        sources = cited[limit.section]
        if not sources:
            if not limit.optional:
                found.append(f"{limit.section!r} cites no kept source")
            continue
        found.extend(_stale(limit, max(s.day for s in sources), instant, reported))
    return tuple(found)


def _stale(limit: Limit, newest: date, instant: datetime, reported: datetime | None) -> list[str]:
    found: list[str] = []
    if limit.age is not None and newest < (instant - limit.age).date():
        found.append(
            f"{limit.section!r}: its newest source, {newest}, is more than"
            f" {limit.age.days} days older than the file"
        )
    if limit.since_earnings and reported is not None and newest < reported.date():
        found.append(
            f"{limit.section!r}: its newest source, {newest}, predates the latest earnings"
            f" date {reported.date()}"
        )
    return found


def flagging(flag: Flag | None, current: tuple[str, ...] | None) -> TypeGuard[Flag]:
    """Whether the ticker feed's flag is why the file is rewritten (`trigger`): it says
    update, and the symbol has a file."""
    return current is not None and flag is not None and flag.update


def trigger(current: tuple[str, ...] | None, flag: Flag | None) -> str | None:
    """Why a symbol's company file is rewritten, given the current file's bar problems
    (None when it has no file) and its ticker feed's flag (None without one); None to
    keep the current version."""
    if current is None:
        return NO_FILE
    if flagging(flag, current):
        return f"the ticker feed flags it: {flag.reason}"
    if current:
        return "it is below the minimum bar: " + "; ".join(current)
    return None
