"""Replay: a run's state at any instant, rebuilt from its events.

The state at T is what the run's events with `at` at or before T add up to, so
between ticks it is the state after the last tick at or before T. Cash starts
at the `run` event's starting cash; each fill moves its quantity into the
position and its price times quantity, plus its cost, out of cash. Each
symbol is marked at its price in the latest snapshot that held it. Sums are
exact to 60 digits, as the broker's are; more is a LedgerError.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, Inexact, localcontext

from stockpicker.core.types import Money, PortfolioState, Symbol, Tick
from stockpicker.ledger.events import (
    FILL,
    RUN,
    SNAPSHOT,
    VALUATION,
    Event,
    Fill,
    LedgerError,
    money_data,
    read_money,
    read_prices,
)
from stockpicker.ledger.store import Ledger

# The broker fills exactly at this precision; replay adds its fills up the same way.
_EXACT = Context(prec=60, traps=[Inexact])


@dataclass(frozen=True)
class RunState:
    """A run's portfolio after its last tick at or before an instant, and its marks."""

    run: str
    tick: int
    tick_at: datetime
    portfolio: PortfolioState
    marks: Mapping[Symbol, Decimal]

    def __post_init__(self) -> None:
        object.__setattr__(self, "marks", dict(self.marks))

    @property
    def unpriced(self) -> tuple[Symbol, ...]:
        """Held symbols that no snapshot so far has priced."""
        return tuple(sorted(s for s in self.portfolio.positions if s not in self.marks))

    @property
    def value(self) -> Money | None:
        """Cash plus every position at its mark; None while a held symbol is unpriced."""
        if self.unpriced:
            return None
        with _exact():
            total = self.portfolio.cash
            for symbol, quantity in self.portfolio.positions.items():
                total = total + Money(quantity * self.marks[symbol], total.currency)
            return total


def replay(events: Sequence[Event]) -> RunState:
    """Folds one run's events, in ledger order, into its state after the last of them."""
    if not events or (events[0].tick, events[0].kind) != (0, RUN):
        raise LedgerError("a run's events must begin with its run event")
    start = events[0]
    cash = read_money(start.data, "starting_cash")
    positions: dict[Symbol, Decimal] = {}
    marks: dict[Symbol, Decimal] = {}
    with _exact():
        for event in events[1:]:
            if event.run != start.run:
                raise LedgerError(f"cannot replay run {event.run} into run {start.run}")
            if event.kind == RUN:
                raise LedgerError(f"run {start.run} has a second run event")
            if event.kind == FILL:
                cash = _fill(event, cash, positions)
            elif event.kind == SNAPSHOT:
                marks.update(_prices(event))
    last = events[-1]
    held = {symbol: quantity for symbol, quantity in positions.items() if quantity != 0}
    return RunState(start.run, last.tick, last.at, PortfolioState(cash, held), marks)


def state_at(ledger: Ledger, run: str, at: datetime | None = None) -> RunState:
    """The run's state at `at`, or after its last recorded event if `at` is None."""
    events = ledger.events(run, until=at)
    if not events:
        if not ledger.events(run, tick=0):
            raise LedgerError(f"no run {run!r} in the ledger")
        raise LedgerError(f"run {run} had not started by then")
    return replay(events)


@contextmanager
def _exact() -> Iterator[None]:
    """Decimal arithmetic that is exact, as the broker's fills are, or a LedgerError."""
    try:
        with localcontext(_EXACT):
            yield
    except Inexact as error:
        raise LedgerError(f"more than {_EXACT.prec} digits to add up exactly") from error


def valuation_event(state: RunState, tick: Tick) -> Event:
    """The run marked to market at a tick, from its replayed state, which holds the marks.

    `positions` and `total` are null while a held symbol is unpriced; `unpriced` lists them.
    The state must be the run's state at that tick.
    """
    if state.tick != tick.sequence or state.tick_at != tick.as_of:
        raise LedgerError(f"run {state.run}'s state is at tick {state.tick}, not {tick.sequence}")
    value = state.value
    with _exact():
        positions = None if value is None else value - state.portfolio.cash
    data = {
        "cash": money_data(state.portfolio.cash),
        "positions": None if positions is None else money_data(positions),
        "total": None if value is None else money_data(value),
        "unpriced": list(state.unpriced),
    }
    return Event(state.run, tick.sequence, VALUATION, VALUATION, tick.as_of, data)


def _fill(event: Event, cash: Money, positions: dict[Symbol, Decimal]) -> Money:
    try:
        fill = Fill.from_data(event.data)
        positions[fill.symbol] = positions.get(fill.symbol, Decimal(0)) + fill.quantity
        return cash - Money(fill.quantity * fill.price, cash.currency) - fill.cost
    except (LedgerError, ValueError) as error:
        raise LedgerError(f"tick {event.tick} fill: {error}") from error


def _prices(event: Event) -> dict[Symbol, Decimal]:
    try:
        return read_prices(event.data)
    except LedgerError as error:
        raise LedgerError(f"tick {event.tick} snapshot: {error}") from error
