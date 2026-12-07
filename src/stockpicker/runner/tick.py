"""The tick runner: every due tick of every active run, on saved packages, safe to repeat.

`run_due` takes its clock (`Inputs.now`) as an input, so tests drive it with a fake
clock, and reads it once per call: every run is ticked as of that instant, however
long the runs before it took. It never fetches prices or runs research: each tick
reads the package the collector saved for its universe, instant and research
settings (`stockpicker.collector`), and fills at the opening prices the collector
saved for that instant. A run's ticks are its universe's cadence instants from its start
(`stockpicker.runner.runs`).

- **A live run** consumes the newest package: a tick past its decision window is
  recorded as skipped, by its `tick` event alone, and never backfilled.
- **A replay run** walks every tick from its start, oldest first, deciding and
  filling each in one pass, since its opening prices are already saved.
- **A tick with no package does not run**: nothing is recorded, and the run waits
  there for a later call. A decided tick whose opening prices are not saved yet
  waits the same way, holding back the run's later ticks.

Every tick that runs records these steps, in order, each keyed by run, tick and step:

1. `tick`: the clock reached it (`stockpicker.ledger.events`).
2. `package`: what the tick is served: `package`, `universe`, `price_set` and
   `research_set` (the package's ID and its three records' IDs), `picker` (the
   picker configuration's ID), `repeat` and `replay`, the run's.
3. `snapshot`: the package's last closes, which mark the run.
4. `valuation`: the run marked to market at them, before trading.
5. `briefing`: what the picker is told (`stockpicker.runner.briefing`).
6. `orders`: the decision: `picker` (the configuration's ID), `kind`, `orders`
   (`stockpicker.pickers.orders`), `notes`, and `error`: null, or why the picker did
   not decide, when the run holds and its notes carry over.
7. `session`: only for a picker that runs model sessions, what they did, whether it
   decided or not (`stockpicker.pickers.claude`).
8. `fill/<SYM>`: the broker's fills at the opening prices (`execute_at_open`).
9. `execution`: `fills` (their count), `rejections` (each order the broker refused,
   with its reason) and `session_open` (the open it filled at); it marks the tick done.

A decided tick without its `execution` is unfilled: a later call reads its decision
back instead of deciding again, and fills it once the opening prices are saved. A
resumed tick writes each step again, which the ledger keeps once, and fills from the
portfolio before the tick's fills, so nothing trades twice; a decision an
interruption left without its `session` event stays without it. A live tick resumed
after its decision window with no decision recorded holds.

A run that cannot tick, because its picker cannot be built or a step conflicts with
what its ledger holds, is reported and left as it is; the other runs still tick. A
ledger event that cannot be read back, or a begun tick whose package is gone, raises
LedgerError and stops the runner: the data directory needs attention.

`run_due` holds the data directory's lock itself. `sp run` holds it for its whole call
(`exclusive`) and ticks through `tick_runs`, which takes a filter over the runs, so it
can tick the live runs or one replay range's runs alone.
"""

from __future__ import annotations

import fcntl
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from stockpicker.broker import execute as broker
from stockpicker.broker.rules import rules_for
from stockpicker.collector.inputs import PackageInputs, load_inputs
from stockpicker.collector.package import Package, find_package
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.clock import Clock
from stockpicker.core.config import ExperimentConfig, Portfolio
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant, parse_instant, utc_now
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import Tick
from stockpicker.data.fills import find_fill_prices, next_open
from stockpicker.ledger.events import (
    FILL,
    ORDERS,
    SESSION,
    TICK,
    Event,
    Fill,
    LedgerError,
    fill_event,
    snapshot_event,
    tick_event,
)
from stockpicker.ledger.replay import replay, valuation_event
from stockpicker.ledger.store import Ledger, LedgerConflictError
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, Picker, PickerError, PickerSetup
from stockpicker.pickers.orders import OrdersError, orders_data, read_orders
from stockpicker.pickers.registry import build_picker
from stockpicker.runner.briefing import package_briefing, run_situation
from stockpicker.runner.runs import Run, active_runs
from stockpicker.universe.definition import UniverseDefinition

PACKAGE = "package"
BRIEFING = "briefing"
EXECUTION = "execution"
TICK_LOCK = ".tick.lock"
LATE = "the decision window passed before the tick was decided"


class RunnerError(Exception):
    """The runner cannot start, for a reason the user can fix."""


@dataclass(frozen=True)
class Inputs:
    """What the runner reads: the data directory, the experiments, the universes they name,
    and the clock."""

    data: DataDir
    experiments: Mapping[str, ExperimentConfig]
    universes: Mapping[str, UniverseDefinition]
    now: Callable[[], datetime] = field(default=utc_now)


class Outcome(StrEnum):
    """Where a tick stands after a call."""

    FILLED = "filled"
    """Decided and filled: done."""
    UNFILLED = "unfilled"
    """Decided; its opening prices are not saved yet."""
    NO_PACKAGE = "no-package"
    """Not run: its package is not saved yet."""
    SKIPPED = "skipped"
    """A live tick whose decision window passed before it ran."""


@dataclass(frozen=True)
class TickResult:
    """What one call did with one tick of one run."""

    run: str
    tick: Tick
    outcome: Outcome
    fills: int = 0
    rejections: int = 0
    error: str | None = None
    session_open: datetime | None = None
    """When the session the tick fills in opens, once it has a package."""


@dataclass(frozen=True)
class RunFailure:
    """A run that could not tick this time, and why."""

    run: str
    error: str


@dataclass(frozen=True)
class Report:
    """What one call did: the ticks it ran, skipped or left waiting, and the runs it could
    not tick."""

    ticks: list[TickResult]
    failures: list[RunFailure]


def run_due(inputs: Inputs) -> Report:
    """Runs every due tick of every active run; one call at a time per data directory.

    Raises RunnerError, before any run ticks, for an experiment whose universe is not
    given."""
    with exclusive(inputs.data):
        return tick_runs(inputs)


def tick_runs(inputs: Inputs, select: Callable[[Run], bool] = lambda run: True) -> Report:
    """`run_due` for a caller that holds the data directory's lock (`exclusive`), ticking
    only the active runs `select` accepts."""
    # One instant for the whole call: a slow run never makes the next one late.
    now = inputs.now()
    ledger = Ledger(inputs.data)
    report = Report([], [])
    seen: set[str] = set()
    for config in inputs.experiments.values():  # checked before any run ticks
        if config.universe not in inputs.universes:
            raise RunnerError(
                f"experiment {config.name} names universe {config.universe!r}, which is not defined"
            )
    for config in inputs.experiments.values():
        universe = inputs.universes[config.universe]
        runner = _Universe(inputs.data, ledger, universe, config.portfolio)
        for run in active_runs(ledger, config, universe):
            if run.run not in seen and select(run):
                seen.add(run.run)
                runner.advance(run, now, report)
    return report


@contextmanager
def exclusive(data: DataDir) -> Iterator[None]:
    """Holds the data directory's lock: one runner, or one `sp run`, at a time. Raises
    RunnerError if another holds it."""
    data.ensure()
    with (data.root / TICK_LOCK).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RunnerError(f"another run is in progress on {data.root}") from error
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@dataclass(frozen=True)
class _Last:
    tick: Tick
    skipped: bool
    done: bool


class _Universe:
    """Ticks the runs of one experiment's universe and portfolio rules."""

    def __init__(
        self, data: DataDir, ledger: Ledger, universe: UniverseDefinition, portfolio: Portfolio
    ):
        self._data = data
        self._ledger = ledger
        self._universe = universe
        self._portfolio = portfolio
        self._digest = universe.research.digest()
        self._calendars: dict[datetime, TradingCalendar] = {}

    def advance(self, run: Run, now: datetime, report: Report) -> None:
        try:
            setup = PickerSetup(run.run, run.picker, self._portfolio, self._data)
            report.ticks.extend(self._advance(run, build_picker(setup), now))
        except (ConfigError, LedgerConflictError) as error:
            report.failures.append(RunFailure(run.run, str(error)))

    def _advance(self, run: Run, picker: Picker, now: datetime) -> list[TickResult]:
        """The run's unfinished tick, then each due tick, oldest first, until one waits."""
        last = _last_tick(self._ledger.events(run.run))
        results: list[TickResult] = []
        if last is not None and not last.skipped and not last.done:
            late = not run.replay and now > last.tick.as_of + self._universe.timing.decision_window
            results.append(self._resume(run, None if late else picker, last.tick))
            if results[-1].outcome is not Outcome.FILLED:
                return results
        timing = self._universe.timing
        clock = Clock(self._calendar(run.start), timing.cadence, timing.decision_window, run.start)
        for due in clock.due(now, None if last is None else last.tick):
            if due.skipped and not run.replay:
                self._ledger.record(tick_event(run.run, due.tick, skipped=True))
                results.append(TickResult(run.run, due.tick, Outcome.SKIPPED))
                continue
            results.append(self._tick(run, picker, due.tick))
            if results[-1].outcome is not Outcome.FILLED:
                break
        return results

    def _calendar(self, start: datetime) -> TradingCalendar:
        if start not in self._calendars:
            self._calendars[start] = TradingCalendar(self._universe.calendar, start=start)
        return self._calendars[start]

    def _package(self, tick: Tick) -> Package | None:
        return find_package(self._data, self._universe.name, tick.as_of, self._digest)

    def _tick(self, run: Run, picker: Picker, tick: Tick) -> TickResult:
        package = self._package(tick)
        if package is None:
            return TickResult(run.run, tick, Outcome.NO_PACKAGE)
        self._ledger.record(tick_event(run.run, tick, skipped=False))
        return self._trade(run, picker, tick, package)

    def _resume(self, run: Run, picker: Picker | None, tick: Tick) -> TickResult:
        """Finishes a tick an earlier call began; with no picker, its decision window has
        passed."""
        package = self._package(tick)
        if package is None:
            raise LedgerError(f"run {run.run} tick {tick.sequence}: its package is gone")
        return self._trade(run, picker, tick, package)

    def _trade(self, run: Run, picker: Picker | None, tick: Tick, package: Package) -> TickResult:
        """Runs or resumes a tick: decides, or reads the decision back, then fills it if
        the opening prices are saved."""
        served = load_inputs(self._data, package)
        self._record(run, tick, PACKAGE, _package_data(run, package))
        self._ledger.record(snapshot_event(run.run, tick, served.prices))
        before = self._pre_trade(run, tick)
        state = replay(before)
        self._ledger.record(valuation_event(state, tick))
        before = self._pre_trade(run, tick)
        briefing = package_briefing(served, run_situation(before, tick), self._portfolio)
        self._record(run, tick, BRIEFING, briefing.to_data())
        decision, error = self._decide(run, picker, tick, before, (briefing, served))
        session_open = next_open(self._calendar(run.start), tick.as_of)
        fills = find_fill_prices(self._data, self._universe.name, tick.as_of)
        if fills is None:
            return TickResult(
                run.run, tick, Outcome.UNFILLED, error=error, session_open=session_open
            )
        rules = rules_for(briefing.constraints.universe, self._portfolio)
        execution = broker.execute_at_open(
            state.portfolio, fills.opens, fills.session_open, decision.orders, rules
        )
        for fill in execution.fills:
            self._ledger.record(fill_event(run.run, tick, _ledger_fill(fill)))
        self._record(run, tick, EXECUTION, _execution_data(execution, fills.session_open))
        return TickResult(
            run.run,
            tick,
            Outcome.FILLED,
            fills=len(execution.fills),
            rejections=len(execution.rejections),
            error=error,
            session_open=fills.session_open,
        )

    def _record(self, run: Run, tick: Tick, step: str, data: Mapping[str, Any]) -> None:
        self._ledger.record(Event(run.run, tick.sequence, step, step, tick.as_of, data))

    def _pre_trade(self, run: Run, tick: Tick) -> list[Event]:
        """The run's events so far, without this tick's fills."""
        events = self._ledger.events(run.run)
        return [e for e in events if not (e.tick == tick.sequence and e.kind == FILL)]

    def _decide(
        self,
        run: Run,
        picker: Picker | None,
        tick: Tick,
        before: Sequence[Event],
        seen: tuple[Briefing, PackageInputs],
    ) -> tuple[Decision, str | None]:
        """The recorded decision, or the picker's, recorded now; with no picker, a hold."""
        recorded = _step([e for e in before if e.tick == tick.sequence], ORDERS)
        if recorded is not None:
            return _read_decision(recorded)
        notes = _last_notes(before)
        briefing, served = seen
        decision, error = Decision((), notes), LATE if picker is None else None
        try:
            if picker is not None:
                decision = picker.decide(briefing, served.prices, notes, served.research)
        except PickerError as failure:
            error = str(failure) or type(failure).__name__
            decision = Decision((), notes, failure.session)
        data = {
            "picker": run.picker.id,
            "kind": run.picker.kind,
            "orders": orders_data(decision.orders),
            "notes": decision.notes,
            "error": error,
        }
        self._record(run, tick, ORDERS, data)
        if decision.session is not None:
            self._record(run, tick, SESSION, decision.session)
        return decision, error


def _package_data(run: Run, package: Package) -> dict[str, Any]:
    return {
        "package": package.id,
        "universe": package.universe_id,
        "price_set": package.price_set,
        "research_set": package.research_set,
        "picker": run.picker.id,
        "repeat": run.repeat,
        "replay": run.replay,
    }


def _step(events: Sequence[Event], step: str) -> Event | None:
    return next((e for e in events if e.step == step), None)


def _last_tick(events: Sequence[Event]) -> _Last | None:
    """The run's latest tick, whether it was skipped and whether it is done, or None
    before its first."""
    ticks = [e for e in events if e.kind == TICK]
    if not ticks:
        return None
    event = ticks[-1]
    try:
        next_due = parse_instant(str(event.data["next_due"]))
        skipped = bool(event.data["skipped"])
    except (KeyError, ValueError) as error:
        raise LedgerError(f"run {event.run} tick {event.tick}: bad tick event: {error}") from error
    done = any(e.tick == event.tick and e.step == EXECUTION for e in events)
    return _Last(Tick(event.tick, event.at, next_due), skipped, done)


def _last_notes(events: Sequence[Event]) -> str:
    """The notes of the run's latest decision, or none."""
    decisions = [e for e in events if e.step == ORDERS]
    return str(decisions[-1].data.get("notes", "")) if decisions else ""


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


def _execution_data(execution: broker.Execution, session_open: datetime) -> dict[str, Any]:
    return {
        "fills": len(execution.fills),
        "session_open": format_instant(session_open),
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
