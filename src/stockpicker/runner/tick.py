"""The tick runner: every due tick of every active run, safe to repeat.

`run_due` takes its clock (`Pacing.now`) and its market-data source as inputs,
so tests drive it with a fake clock and fixture bars. For each active run it
first finishes the run's last tick if an interruption left it unfinished, then
runs each tick the clock says is due, oldest first. A tick past its decision
window is recorded as skipped, by its `tick` event alone. Every other tick
records these steps, in order, each keyed by run, tick and step:

1. `tick`: the clock reached it.
2. `capture`: the experiment's bars are captured up to now, once per call, and
   the tick's snapshot instant is fixed: when that capture finished, at or
   after the tick's as-of. Its data: `as_of`, `expected` (the session close
   every symbol needed a bar for), `attempts`, `missing` (symbols the capture
   still lacked after its retries), `stale` (priced from an older bar) and
   `unpriced` (no bar at all).
3. `snapshot`: the latest price of each universe symbol as of that instant.
4. `valuation`: the run marked to market at the snapshot.
5. Research, which fixes the tick's research set, goes here.
6. `briefing`: what the picker is told (`stockpicker.pickers.briefing`).
7. `orders`: the picker's decision: `picker` (its kind), `orders`
   (`stockpicker.pickers.orders`), `notes`, and `error`: null, or why the
   picker could not decide, when the run holds and its notes carry over.
8. `fill/<SYM>`: the broker's fills at the snapshot.
9. `execution`: `fills` (their count) and `rejections` (each order the broker
   refused, with its reason); it marks the tick done.

A resumed tick writes each step again, which the ledger keeps once, but reads
back the capture instant and the picker's decision instead of redoing them,
and fills from the portfolio before the tick's fills, so nothing trades twice.
"""

from __future__ import annotations

import fcntl
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from stockpicker.broker import execute as broker
from stockpicker.broker.rules import rules_for
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.clock import Clock
from stockpicker.core.config import ExperimentConfig
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.core.types import PriceSnapshot, Symbol, Tick
from stockpicker.data.capture import Pacing, SourceFactory, capture_universe
from stockpicker.data.store import MarketStore
from stockpicker.ledger.events import (
    FILL,
    ORDERS,
    TICK,
    Event,
    Fill,
    LedgerError,
    fill_event,
    snapshot_event,
    tick_event,
)
from stockpicker.ledger.replay import replay, valuation_event
from stockpicker.ledger.store import Ledger
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, Picker, PickerError, PickerSetup
from stockpicker.pickers.orders import OrdersError, orders_data, read_orders
from stockpicker.pickers.registry import build_picker
from stockpicker.runner.briefing import build_briefing
from stockpicker.runner.runs import PlannedRun, active_runs

CAPTURE = "capture"
BRIEFING = "briefing"
EXECUTION = "execution"
TICK_LOCK = ".tick.lock"


class RunnerError(Exception):
    """The runner cannot start, for a reason the user can fix."""


@dataclass(frozen=True)
class Inputs:
    """What the runner reads and drives: the data directory, the experiments, the
    market-data source and the clock."""

    data: DataDir
    experiments: Mapping[str, ExperimentConfig]
    source: SourceFactory
    pacing: Pacing = field(default_factory=Pacing)


@dataclass(frozen=True)
class TickResult:
    """What one tick of one run did."""

    run: str
    tick: Tick
    skipped: bool = False
    fills: int = 0
    rejections: int = 0
    error: str | None = None
    missing: tuple[Symbol, ...] = ()


def run_due(inputs: Inputs) -> list[TickResult]:
    """Runs every due tick of every active run; one call at a time per data directory."""
    with _exclusive(inputs.data):
        ledger = Ledger(inputs.data)
        results: list[TickResult] = []
        for config in inputs.experiments.values():
            runs = active_runs(ledger, config)
            if runs:
                results += _Experiment(config, inputs, ledger).advance(runs)
        return results


@contextmanager
def _exclusive(data: DataDir) -> Iterator[None]:
    data.ensure()
    with (data.root / TICK_LOCK).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RunnerError(f"another sp tick is running on {data.root}") from error
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@dataclass(frozen=True)
class _Captured:
    as_of: datetime
    expected: datetime | None
    attempts: int
    missing: tuple[Symbol, ...]


@dataclass(frozen=True)
class _Market:
    prices: PriceSnapshot
    missing: tuple[Symbol, ...]


class _Experiment:
    """One experiment's runs, sharing one capture per call."""

    def __init__(self, config: ExperimentConfig, inputs: Inputs, ledger: Ledger):
        self._config = config
        self._inputs = inputs
        self._ledger = ledger
        self._store = MarketStore(inputs.data)
        self._rules = rules_for(config.universe.symbols, config.portfolio)
        self._captured: _Captured | None = None
        self._calendars: dict[datetime, TradingCalendar] = {}

    def advance(self, runs: Sequence[PlannedRun]) -> list[TickResult]:
        now = self._inputs.pacing.now()
        results: list[TickResult] = []
        for plan in runs:
            picker = build_picker(PickerSetup(plan.run, self._config, plan.spec, self._inputs.data))
            results += self._advance(plan, picker, now)
        return results

    def _advance(self, plan: PlannedRun, picker: Picker, now: datetime) -> list[TickResult]:
        events = self._ledger.events(plan.run)
        last = _last_tick(events)
        results: list[TickResult] = []
        if last is not None and not last[1] and not _done(events, last[0].sequence):
            results.append(self._trade(plan, picker, last[0]))
        start = events[0].at
        timing = self._config.timing
        clock = Clock(self._calendar(start), timing.cadence, timing.decision_window, start)
        for due in clock.due(now, None if last is None else last[0]):
            if due.skipped:
                self._ledger.record(tick_event(plan.run, due.tick, skipped=True))
                results.append(TickResult(plan.run, due.tick, skipped=True))
            else:
                results.append(self._trade(plan, picker, due.tick))
        return results

    def _calendar(self, start: datetime) -> TradingCalendar:
        if start not in self._calendars:
            self._calendars[start] = TradingCalendar(self._config.universe.calendar, start=start)
        return self._calendars[start]

    def _trade(self, plan: PlannedRun, picker: Picker, tick: Tick) -> TickResult:
        run = plan.run
        self._ledger.record(tick_event(run, tick, skipped=False))
        market = self._market(run, tick)
        self._ledger.record(snapshot_event(run, tick, market.prices))
        state = replay(self._pre_trade(run, tick))
        self._ledger.record(valuation_event(state, tick))
        # Lifecycle step 5, research, records the tick's research set here.
        before = self._pre_trade(run, tick)
        briefing = build_briefing(before, tick, self._config)
        self._record(run, tick, BRIEFING, briefing.to_data())
        decision, error = self._decide(plan, picker, tick, before, (briefing, market.prices))
        execution = broker.execute(state.portfolio, market.prices, decision.orders, self._rules)
        for fill in execution.fills:
            self._ledger.record(fill_event(run, tick, _ledger_fill(fill)))
        self._record(run, tick, EXECUTION, _execution_data(execution))
        return TickResult(
            run,
            tick,
            fills=len(execution.fills),
            rejections=len(execution.rejections),
            error=error,
            missing=market.missing,
        )

    def _record(self, run: str, tick: Tick, step: str, data: Mapping[str, Any]) -> None:
        self._ledger.record(Event(run, tick.sequence, step, step, tick.as_of, data))

    def _pre_trade(self, run: str, tick: Tick) -> list[Event]:
        """The run's events so far, without this tick's fills."""
        events = self._ledger.events(run)
        return [e for e in events if not (e.tick == tick.sequence and e.kind == FILL)]

    def _market(self, run: str, tick: Tick) -> _Market:
        """The tick's snapshot, from its recorded capture instant or a fresh capture."""
        recorded = _step(self._ledger.events(run, tick=tick.sequence), CAPTURE)
        captured = self._capture() if recorded is None else _read_captured(recorded)
        symbols = self._config.universe.symbols
        snapshot = self._store.snapshot(symbols, captured.as_of, captured.expected)
        if recorded is None:
            expected = captured.expected
            data = {
                "as_of": format_instant(captured.as_of),
                "expected": None if expected is None else format_instant(expected),
                "attempts": captured.attempts,
                "missing": list(captured.missing),
                "stale": sorted(snapshot.stale),
                "unpriced": sorted(snapshot.missing),
            }
            self._record(run, tick, CAPTURE, data)
        return _Market(snapshot.prices, captured.missing)

    def _capture(self) -> _Captured:
        if self._captured is None:
            inputs = self._inputs
            report = capture_universe(self._config, self._store, inputs.source, inputs.pacing)
            self._captured = _Captured(
                report.finished, report.expected, report.attempts, report.missing
            )
        return self._captured

    def _decide(
        self,
        plan: PlannedRun,
        picker: Picker,
        tick: Tick,
        before: Sequence[Event],
        seen: tuple[Briefing, PriceSnapshot],
    ) -> tuple[Decision, str | None]:
        """The recorded decision, or the picker's, recorded now."""
        recorded = _step([e for e in before if e.tick == tick.sequence], ORDERS)
        if recorded is not None:
            return _read_decision(recorded)
        notes = _last_notes(before)
        briefing, prices = seen
        error: str | None = None
        try:
            decision = picker.decide(briefing, prices, notes)
        except PickerError as failure:
            decision, error = Decision((), notes), str(failure) or type(failure).__name__
        data = {
            "picker": plan.spec.kind,
            "orders": orders_data(decision.orders),
            "notes": decision.notes,
            "error": error,
        }
        self._record(plan.run, tick, ORDERS, data)
        return decision, error


def _step(events: Sequence[Event], step: str) -> Event | None:
    return next((e for e in events if e.step == step), None)


def _last_tick(events: Sequence[Event]) -> tuple[Tick, bool] | None:
    """The run's latest tick and whether it was skipped, or None before its first."""
    ticks = [e for e in events if e.kind == TICK]
    if not ticks:
        return None
    event = ticks[-1]
    try:
        next_due = parse_instant(str(event.data["next_due"]))
        return Tick(event.tick, event.at, next_due), bool(event.data["skipped"])
    except (KeyError, ValueError) as error:
        raise LedgerError(f"run {event.run} tick {event.tick}: bad tick event: {error}") from error


def _done(events: Sequence[Event], tick: int) -> bool:
    return any(e.tick == tick and e.step == EXECUTION for e in events)


def _last_notes(events: Sequence[Event]) -> str:
    """The notes of the run's latest decision, or none."""
    decisions = [e for e in events if e.step == ORDERS]
    return str(decisions[-1].data.get("notes", "")) if decisions else ""


def _read_captured(event: Event) -> _Captured:
    try:
        expected = event.data["expected"]
        return _Captured(
            parse_instant(str(event.data["as_of"])),
            None if expected is None else parse_instant(str(expected)),
            int(event.data["attempts"]),
            tuple(Symbol(str(s)) for s in event.data["missing"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise LedgerError(
            f"run {event.run} tick {event.tick}: bad capture event: {error}"
        ) from error


def _read_decision(event: Event) -> tuple[Decision, str | None]:
    try:
        orders = read_orders(event.data.get("orders"))
    except OrdersError as error:
        raise LedgerError(
            f"run {event.run} tick {event.tick}: bad orders event: {error}"
        ) from error
    failure = event.data.get("error")
    decision = Decision(orders, str(event.data.get("notes", "")))
    return decision, None if failure is None else str(failure)


def _ledger_fill(fill: broker.Fill) -> Fill:
    sign = -1 if fill.order.side is broker.Side.SELL else 1
    return Fill(fill.order.symbol, sign * fill.order.quantity, fill.price, fill.cost)


def _execution_data(execution: broker.Execution) -> dict[str, Any]:
    return {
        "fills": len(execution.fills),
        "rejections": [
            {
                "symbol": r.target.symbol,
                "weight": str(r.target.weight),
                "reason": r.reason.value,
                "detail": r.detail,
            }
            for r in execution.rejections
        ],
    }
