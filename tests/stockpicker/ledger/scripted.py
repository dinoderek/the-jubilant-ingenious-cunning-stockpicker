"""A scripted ledger shared by the ledger and `sp` tests.

Run `r1` starts with 100,000 USD and trades over five ticks; run `r2` starts with
50,000 USD and only ticks. Tick 3 is skipped, tick 4's snapshot lacks AAPL, and
tick 5 lands in a later data-directory partition. Run r1 is valued at ticks 1
and 4, from its events so far.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from stockpicker.core.types import Money, PriceSnapshot, Symbol, Tick
from stockpicker.ledger.events import (
    Event,
    Fill,
    fill_event,
    run_event,
    snapshot_event,
    tick_event,
)
from stockpicker.ledger.replay import replay, valuation_event
from stockpicker.ledger.store import Ledger

AAPL, MSFT = Symbol("AAPL"), Symbol("MSFT")
START = datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
AT = {
    1: datetime(2026, 12, 1, 21, 15, tzinfo=UTC),
    2: datetime(2026, 12, 2, 21, 15, tzinfo=UTC),
    3: datetime(2026, 12, 3, 21, 15, tzinfo=UTC),
    4: datetime(2026, 12, 4, 21, 15, tzinfo=UTC),
    5: datetime(2026, 12, 21, 21, 15, tzinfo=UTC),
}


def tick(sequence: int) -> Tick:
    following = AT.get(sequence + 1, AT[sequence] + timedelta(days=1))
    return Tick(sequence, AT[sequence], following)


def usd(amount: str) -> Money:
    return Money(Decimal(amount))


def snapshot(sequence: int, **prices: str) -> PriceSnapshot:
    return PriceSnapshot(AT[sequence], {Symbol(s): Decimal(p) for s, p in prices.items()})


def script() -> list[Event]:
    """Every event of the scripted ledger, in the order a tick runner would record them."""
    one, two = snapshot(1, AAPL="100", MSFT="200"), snapshot(2, AAPL="110", MSFT="190")
    events: list[Event | str] = [
        run_event("r1", START, usd("100000"), experiment="mvp", created_at="2026-12-01T09:30Z"),
        run_event("r2", START, usd("50000"), experiment="mvp"),
        tick_event("r1", tick(1), skipped=False),
        snapshot_event("r1", tick(1), one),
        fill_event("r1", tick(1), Fill(AAPL, Decimal("100"), Decimal("100"), usd("5"))),
        fill_event("r1", tick(1), Fill(MSFT, Decimal("50"), Decimal("200"), usd("5"))),
        "valuation 1",
        tick_event("r2", tick(1), skipped=False),
        tick_event("r1", tick(2), skipped=False),
        snapshot_event("r1", tick(2), two),
        Event("r1", 2, "briefing", "briefing", AT[2], {"cash": "79990", "note": "hold\nor not"}),
        fill_event("r1", tick(2), Fill(AAPL, Decimal("-40"), Decimal("110"), usd("2.2"))),
        tick_event("r1", tick(3), skipped=True),
        tick_event("r1", tick(4), skipped=False),
        snapshot_event("r1", tick(4), snapshot(4, MSFT="195")),
        fill_event("r1", tick(4), Fill(MSFT, Decimal("-50"), Decimal("195"), usd("4.875"))),
        "valuation 4",
        tick_event("r1", tick(5), skipped=False),
        snapshot_event("r1", tick(5), snapshot(5, AAPL="120", MSFT="210")),
    ]
    return _valued(events)


def _valued(script: list[Event | str]) -> list[Event]:
    """Replaces each `valuation <n>` with r1's valuation from its events so far."""
    events: list[Event] = []
    for item in script:
        if isinstance(item, str):
            sequence = tick(int(item.split()[1]))
            events.append(valuation_event(replay([e for e in events if e.run == "r1"]), sequence))
        else:
            events.append(item)
    return events


def record_script(ledger: Ledger) -> Ledger:
    """Records the script into the ledger; returns the ledger."""
    for event in script():
        assert ledger.record(event)
    return ledger
