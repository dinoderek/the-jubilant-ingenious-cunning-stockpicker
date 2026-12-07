"""What the acceptance tests read back from `sp` output and the ledger."""

from __future__ import annotations

from datetime import datetime

from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.events import Event
from tests.stockpicker.cli.run_harness import Harness, Result
from tests.stockpicker.runner.simulated import HOUR

KO_LEAVES = {"AAPL": "", "MSFT": "", "KO": "2026-12-02T00:00:00Z"}
"""The `sim` members, KO leaving before the second tick."""


def packages(result: Result) -> list[str]:
    """The IDs of the packages an `sp run` call collected, oldest first."""
    return [line.split()[-1] for line in result.out if line.startswith("  20")]


def shown(harness: Harness, package: str) -> dict[str, str]:
    """`sp package show`'s first lines, by their first word: the package, universe,
    price set and research set IDs."""
    lines = harness.sp("package", "show", package).out
    named = {"package": lines[0], "universe": lines[1], "price": lines[2], "research": lines[5]}
    return {key: line.split(":")[0].split()[-1] for key, line in named.items()}


def run_of(harness: Harness, prefix: str) -> str:
    """The one run whose ID starts with `prefix`."""
    [found] = [run for run in harness.runs() if run.startswith(prefix)]
    return found


def at(instant: datetime) -> str:
    return format_instant(instant)


def opening(tick: datetime) -> datetime:
    """The `sim` session open a tick fills at."""
    return tick + HOUR


def fills(events: list[Event], tick: int) -> dict[str, Event]:
    """A tick's fills, by symbol."""
    return {e.data["symbol"]: e for e in events if e.tick == tick and e.kind == "fill"}
