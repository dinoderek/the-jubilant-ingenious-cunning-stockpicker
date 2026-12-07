"""A scripted ledger and filed records for the results tables and `sp report` tests.

Experiment `exp` has one picker configuration, `lean`, run three times from `START`
over three ticks, a baseline `index`, and a replay run of `lean`:

- `lean-r1` decides every tick: 100,000, 101,000 then 102,000 (+2.00%).
- `lean-r2` decides tick 1, fails tick 2 (its sessions crashed) and is refused by the
  cutoff guard at tick 3; 100,000, 99,000 then 98,000 (-2.00%).
- `lean-r3` is late at tick 1, decides tick 2 (100,500) and skips tick 3.
- `index-r1` decides every tick: 100,000, 100,200 then 100,400 (+0.40%).
- `replay-r1` is a replay run of `lean`: 100,000, 100,100 then 100,300 (+0.30%).

Every picker session reports model `claude-m` and spends 10 + 5 + 100 + 1,000 tokens.
Ticks are served the universe `u-0001`, price sets `ps-<tick>` and research sets
`rs-<tick>`; the filed records hold what the entity tables list.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.events import (
    LATE,
    ORDERS,
    PACKAGE,
    SESSION,
    TICK,
    VALUATION,
    Event,
    money_data,
    run_event,
)
from stockpicker.ledger.filed import PRICES, RESEARCH, RESEARCH_SETS, UNIVERSES, file_record
from stockpicker.ledger.store import Ledger
from tests.stockpicker.report.scripted import usd

START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
AT = {n: START + timedelta(days=n, hours=1) for n in (1, 2, 3)}
PICKER = "lean-11111111"
INDEX = "index-22222222"
UNIVERSE = "u-0001"
MODEL = "claude-m"
TOKENS = {"input": 10, "output": 5, "cache_creation": 100, "cache_read": 1000}
SETTINGS = {"model": "sonnet", "effort": "medium", "prompt": "0f0f0f0f"}
PORTFOLIO = {"starting_cash": "100000", "currency": "USD"}
RUNS = ("lean-r1", "lean-r2", "lean-r3", "index-r1", "replay-r1")
VALUES = {
    "lean-r1": ("100000", "101000", "102000"),
    "lean-r2": ("100000", "99000", "98000"),
    "lean-r3": ("100000", "100500", None),
    "index-r1": ("100000", "100200", "100400"),
    "replay-r1": ("100000", "100100", "100300"),
}
STATUS = {
    "lean-r2": (
        None,
        ("failed", "no decide session finished in 1 attempts"),
        ("refused", "refused by the cutoff guard, held without a retry"),
    ),
    "lean-r3": ("late", None, "skipped"),
}


def _start(run: str) -> Event:
    baseline = run.startswith("index")
    return run_event(
        run,
        START,
        usd("100000"),
        experiment="exp",
        picker=INDEX if baseline else PICKER,
        name="index" if baseline else "lean",
        kind="buy-and-hold-index" if baseline else "claude",
        baseline=baseline,
        settings={} if baseline else SETTINGS,
        portfolio=PORTFOLIO,
        universe="u",
        research="digest",
        repeat=int(run[-1]),
        replay=run.startswith("replay"),
    )


def _tick(run: str, tick: int, status: Any) -> list[Event]:
    at = AT[tick]
    skipped = status == "skipped"
    next_due = format_instant(at + timedelta(days=1))
    events = [Event(run, tick, TICK, TICK, at, {"next_due": next_due, "skipped": skipped})]
    if skipped:
        return events
    served = {
        "package": f"p-{tick}",
        "universe": UNIVERSE,
        "price_set": f"ps-{tick}",
        "research_set": f"rs-{tick}",
    }
    events.append(Event(run, tick, PACKAGE, PACKAGE, at, served))
    total = VALUES[run][tick - 1]
    value = money_data(usd(total)) if total else None
    valued: dict[str, Any] = {
        "cash": money_data(usd("0")),
        "positions": value,
        "total": value,
        "unpriced": [],
    }
    events.append(Event(run, tick, VALUATION, VALUATION, at, valued))
    error, outcome = _error(status)
    events.append(Event(run, tick, ORDERS, ORDERS, at, {"orders": [], "notes": "", "error": error}))
    if not run.startswith("index") and status != "late":
        data = {"outcome": outcome, "attempts": 1, "tokens": TOKENS, "sessions": [_session()]}
        events.append(Event(run, tick, SESSION, SESSION, at, data))
    return events


def _session() -> dict[str, Any]:
    return {"purpose": "decide", "model": MODEL, "outcome": "ok", "tokens": TOKENS}


def _error(status: Any) -> tuple[str | None, str]:
    if status == "late":
        return LATE, "orders"
    if isinstance(status, tuple):
        return status[1], status[0]
    return None, "orders"


def script() -> list[Event]:
    """Every event of the scripted ledger."""
    events = [_start(run) for run in RUNS]
    for tick in (1, 2, 3):
        for run in RUNS:
            statuses = STATUS.get(run, (None, None, None))
            events += _tick(run, tick, statuses[tick - 1])
    return events


def file_records(data: DataDir) -> None:
    """Files two resolutions of the universe, three price sets and research sets, and
    the research outputs their tokens come from."""
    universe = {"schema": 1, "universe": "u", "id": UNIVERSE, "symbols": ["AAPL", "MSFT"]}
    for tick in (1, 2):
        file_record(data, UNIVERSES, AT[tick], {**universe, "instant": format_instant(AT[tick])})
    for tick in (1, 2, 3):
        at = format_instant(AT[tick])
        price_set = {"id": f"ps-{tick}", "universe": "u", "universe_id": UNIVERSE, "instant": at}
        missing = ["MSFT"] if tick == 3 else []
        file_record(
            data, PRICES, AT[tick], {**price_set, "symbols": ["AAPL", "MSFT"], "missing": missing}
        )
        gaps = [{"outcome": "rejected"}, {"outcome": "failed"}] if tick == 2 else []
        research_set = {
            "id": f"rs-{tick}",
            "universe": "u",
            "universe_id": UNIVERSE,
            "instant": at,
            "settings": "digest",
            "withheld": ["MSFT"] if tick == 1 else [],
            "gaps": gaps,
            "drops": [{"reason": "undated"}] * tick,
        }
        file_record(data, RESEARCH_SETS, AT[tick], research_set)
        for subject in ("market", "AAPL"):
            product = "market_feed" if subject == "market" else "ticker_feed"
            output = {"universe_id": UNIVERSE, "instant": at, "product": product}
            output["subject"] = subject
            counted = {"round": 1, "searches": 2, "fetches": 1}
            sessions = [
                {**counted, "purpose": "research", "tokens": TOKENS},
                {**counted, "purpose": "review", "searches": 0, "tokens": {**TOKENS, "output": 0}},
            ]
            file_record(data, RESEARCH, AT[tick], {**output, "sessions": sessions})


def record_script(ledger: Ledger, data: DataDir) -> None:
    """Records the scripted events into the ledger and files the records."""
    for event in script():
        assert ledger.record(event)
    file_records(data)
