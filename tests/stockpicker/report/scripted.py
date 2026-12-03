"""A scripted multi-run ledger for the report and `sp report` tests.

Experiment `mvp` has one picker run and two baselines over three ticks:

- `mvp.picker.1` (claude) is valued at 100,000, 101,000.50, then unpriced; its
  sessions are 1, 2 and 1, with known tokens.
- `mvp.index` is valued at 100,000, 99,500 and 99,000.004.
- `mvp.equal-weight` skips tick 2, so it has no valuation then.

Every run records tick 1's research set, which refreshed two subjects in three
sessions; tick 2's set refreshed nothing. Experiment `other` has one run with no
sessions, and run `loose` names no experiment.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from stockpicker.core.types import Money
from stockpicker.ledger.events import (
    RESEARCH_SET,
    SESSION,
    VALUATION,
    Event,
    money_data,
    run_event,
)
from stockpicker.ledger.store import Ledger

START = datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
AT = {
    1: datetime(2026, 12, 1, 21, 15, tzinfo=UTC),
    2: datetime(2026, 12, 2, 21, 15, tzinfo=UTC),
    3: datetime(2026, 12, 3, 21, 15, tzinfo=UTC),
}
PICKER, INDEX, EQUAL = "mvp.picker.1", "mvp.index", "mvp.equal-weight"


def usd(amount: str) -> Money:
    return Money(Decimal(amount))


def tokens(fresh: int, output: int, written: int, read: int) -> dict[str, int]:
    return {"input": fresh, "output": output, "cache_creation": written, "cache_read": read}


def valuation(run: str, tick: int, total: str | None) -> Event:
    value = None if total is None else money_data(usd(total))
    data: dict[str, Any] = {
        "cash": money_data(usd("0")),
        "positions": value,
        "total": value,
        "unpriced": [],
    }
    return Event(run, tick, VALUATION, VALUATION, AT[tick], data)


def session(run: str, tick: int, attempts: int, used: dict[str, int]) -> Event:
    data = {"outcome": "orders", "attempts": attempts, "tokens": used, "sessions": []}
    return Event(run, tick, SESSION, SESSION, AT[tick], data)


def research_set(run: str, tick: int, refreshes: list[Any]) -> Event:
    data = {"schema": 1, "as_of": f"set {tick}", "dossiers": [], "refreshes": refreshes}
    return Event(run, tick, RESEARCH_SET, RESEARCH_SET, AT[tick], data)


def refresh(used: dict[str, int], sessions: int) -> dict[str, Any]:
    return {"subject": "AAPL", "tokens": used, "sessions": [{"outcome": "ok"}] * sessions}


TICK_1_REFRESHES = [refresh(tokens(50, 500, 10, 0), 1), refresh(tokens(60, 600, 0, 5), 2)]


def start(run: str, kind: str, baseline: bool, experiment: str = "mvp") -> Event:
    return run_event(run, START, usd("100000"), experiment=experiment, kind=kind, baseline=baseline)


def script() -> list[Event]:
    """Every event of the scripted ledger."""
    return [
        start(PICKER, "claude", False),
        start(INDEX, "buy-and-hold-index", True),
        start(EQUAL, "equal-weight", True),
        start("other.picker.1", "claude", False, experiment="other"),
        run_event("loose", START, usd("5000")),
        *(research_set(run, 1, TICK_1_REFRESHES) for run in (PICKER, INDEX, EQUAL)),
        valuation(PICKER, 1, "100000"),
        session(PICKER, 1, 1, tokens(100, 20, 300, 1000)),
        valuation(INDEX, 1, "100000"),
        valuation(EQUAL, 1, "100000"),
        valuation("other.picker.1", 1, "100001"),
        research_set(PICKER, 2, []),
        valuation(PICKER, 2, "101000.50"),
        session(PICKER, 2, 2, tokens(200, 40, 0, 2000)),
        valuation(INDEX, 2, "99500"),
        valuation(PICKER, 3, None),
        session(PICKER, 3, 1, tokens(10, 5, 0, 0)),
        valuation(INDEX, 3, "99000.004"),
        valuation(EQUAL, 3, "102345.678"),
    ]


def record_script(ledger: Ledger) -> Ledger:
    """Records the script into the ledger; returns the ledger."""
    for event in script():
        assert ledger.record(event)
    return ledger
