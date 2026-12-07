"""Everything that is due for one experiment: what `sp run` does, in one call.

`run_experiment` composes the stages and adds no reuse of its own: each stage looks its
output up before computing (`stockpicker.collector`, `stockpicker.runner.tick`), so a
repeat does no work and an interrupted call resumes where it stopped. It holds the data
directory's lock (`exclusive`) throughout; a second call stops with a RunnerError.

**A live call** (no span) at `now`:

1. creates the live runs the experiment lacks, from `now`, and keeps the ones it has: a
   run's ID includes its start, so a repeat must find the runs rather than make new ones;
2. captures the members' bars when the session that last closed is not stored yet, which
   must happen before a cutoff for its package's price set to count them. It does nothing
   once they are stored, so a call between ticks writes nothing;
3. ticks the live runs. A tick with no package is collected, one decided with no fill
   prices has them collected once the open has printed, and the runs tick again, until
   nothing more is saved. A tick decided before the open stays decided and unfilled: the
   call returns, and the next call after the open fills it.

**A replay call** (a span) over cadence instants from `span.start` to `span.end`:

1. refuses, before writing anything, a span that has not come, holds no tick, starts
   before the membership file's valid-from date, or holds an instant with no saved
   package that is beyond the universe's collection window;
2. creates the replay runs from `span.start`, collects every instant's package, oldest
   first, and ticks those runs as of `span.end`, so none walks past it.

A collection that fails (a source that is down, a symbol with no bar, a research set
that cannot be built) is recorded in `Summary.problems` and stops further collection in
this call; what is saved stays, and the ticks before it still run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from stockpicker.collector.collect import (
    CollectError,
    Collector,
    MarketFactory,
    NotYet,
)
from stockpicker.collector.package import PackageError, find_package
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.clock import Clock
from stockpicker.core.config import ExperimentConfig
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.data.capture import CaptureReport, Pacing, capture_universe, latest_close
from stockpicker.data.served import ServedError
from stockpicker.data.source import SourceError
from stockpicker.data.store import MarketStore
from stockpicker.ledger.store import Ledger
from stockpicker.research.researchset import ResearchSetError
from stockpicker.runner.runs import Run, active_runs, create_planned, planned_runs
from stockpicker.runner.tick import Inputs, Outcome, RunnerError, TickResult, exclusive, tick_runs
from stockpicker.universe.definition import UniverseDefinition
from stockpicker.universe.membership import UniverseError

_CALENDAR_REACH = timedelta(days=21)
"""How far before now the capture check's calendar reaches: past the fortnight in which
the latest close is looked for."""

COLLECT_ERRORS = (
    CollectError,
    ServedError,
    SourceError,
    ResearchSetError,
    UniverseError,
    PackageError,
)
"""What a collection can fail with for a reason an operator can act on."""


@dataclass(frozen=True)
class Span:
    """A past range of instants, `start` and `end` included."""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class Request:
    """What one call is asked to do: an experiment on its universe, and over what.

    `market` opens the source of bars, opening prices and earnings dates, `pacing` gives
    the clock; with no `span` the call is live."""

    data: DataDir
    config: ExperimentConfig
    universe: UniverseDefinition
    market: MarketFactory
    pacing: Pacing
    span: Span | None = None


@dataclass(frozen=True)
class Problem:
    """Something a call could not do, and why."""

    where: str
    error: str


@dataclass(frozen=True)
class Summary:
    """What one call did."""

    experiment: str
    at: datetime
    span: Span | None
    runs: int
    """The runs the call concerns."""
    started: int
    """Those it created."""
    captured: CaptureReport | None
    """The capture it ran, if one was due."""
    collected: tuple[tuple[datetime, str], ...]
    """The instant and ID of each package it saved."""
    reused: int
    """The packages it found already saved."""
    ticks: tuple[TickResult, ...]
    """Each tick it ran or left waiting, in its final state, by instant."""
    problems: tuple[Problem, ...]

    @property
    def idle(self) -> bool:
        """Whether the call found nothing to do."""
        return not (self.started or self.captured or self.collected or self.ticks)


def run_experiment(request: Request) -> Summary:
    """Does everything due for the request (module docstring); one call at a time per data
    directory.

    Raises RunnerError if another call holds the data directory, the experiment's universe
    is not the one given, the span is empty or in the future, or a run the ledger holds is
    of the other kind; CollectError for a span instant that cannot be collected; UniverseError
    for an instant before the membership file's valid-from date; ConfigError for a run
    whose picker cannot be built; ClockError if the calendar does not reach the span.
    """
    with exclusive(request.data):
        return _Call(request).run()


class _Call:
    def __init__(self, request: Request):
        self._request = request
        self._universe = request.universe
        self._data = request.data
        self._digest = request.universe.research.digest()
        self._collector = Collector(request.data, request.universe, request.market, request.pacing)
        self._ticks: dict[tuple[str, int], TickResult] = {}
        self._failed: dict[str, str] = {}
        self._problems: list[Problem] = []
        self._collected: list[tuple[datetime, str]] = []
        self._reused = 0
        self._tried: set[datetime] = set()
        self._filled: set[datetime] = set()

    def run(self) -> Summary:
        request, span = self._request, self._request.span
        if request.config.universe != self._universe.name:
            raise RunnerError(
                f"experiment {request.config.name} runs on {request.config.universe},"
                f" not {self._universe.name}"
            )
        now = request.pacing.now()
        instants = [] if span is None else self._instants(span, now)
        runs, started = self._start_runs(now)
        captured = None
        if span is None:
            captured = self._capture(now)
        else:
            for instant in instants:
                if not self._collect(instant):
                    break
        self._settle()
        problems = [*self._problems, *(Problem(r, e) for r, e in sorted(self._failed.items()))]
        if captured is not None and captured.missing and captured.expected is not None:
            close = format_instant(captured.expected)
            missing = ", ".join(captured.missing)
            problems.append(
                Problem("capture", f"no bar of {missing} for the session closing {close}")
            )
        ticks = sorted(self._ticks.values(), key=lambda t: (t.tick.as_of, t.run))
        return Summary(
            experiment=request.config.name,
            at=now if span is None else span.end,
            span=span,
            runs=runs,
            started=started,
            captured=captured,
            collected=tuple(self._collected),
            reused=self._reused,
            ticks=tuple(ticks),
            problems=tuple(problems),
        )

    # Before any write: the instants a span asks for, each of which must be collectable.

    def _instants(self, span: Span, now: datetime) -> list[datetime]:
        if span.start >= span.end:
            raise RunnerError("the range must start before it ends")
        if span.end > now:
            raise RunnerError(f"{format_instant(span.end)} has not come yet")
        timing = self._universe.timing
        calendar = TradingCalendar(self._universe.calendar, start=span.start)
        clock = Clock(calendar, timing.cadence, timing.decision_window, span.start)
        instants = [due.tick.as_of for due in clock.due(span.end)]
        if not instants:
            raise RunnerError(
                f"universe {self._universe.name} has no tick from {format_instant(span.start)}"
                f" to {format_instant(span.end)}"
            )
        self._universe.membership.members_at(instants[0])
        for instant in instants:
            self._collector.check(instant)
        return instants

    # The runs.

    def _start_runs(self, now: datetime) -> tuple[int, int]:
        """Creates the runs the experiment lacks; returns how many it concerns and how many
        are new."""
        config, universe, span = self._request.config, self._universe, self._request.span
        start = now if span is None else span.start
        planned = planned_runs(config, universe, start, span is not None)
        if span is None:
            active = active_runs(Ledger(self._data), config, universe)
            have = {(run.picker.id, run.repeat) for run in active if not run.replay}
            lacking = [plan for plan in planned if (plan.picker.id, plan.repeat) not in have]
        else:
            lacking = planned
        try:
            created = create_planned(self._data, config, universe, lacking)
        except ValueError as error:
            raise RunnerError(str(error)) from error
        return len(planned), sum(new for _, new in created)

    def _select(self) -> Callable[[Run], bool]:
        span = self._request.span
        if span is None:
            return lambda run: not run.replay
        return lambda run: run.replay and run.start == span.start

    # Capture, before a cutoff.

    def _capture(self, now: datetime) -> CaptureReport | None:
        """Captures the members' bars when the session that last closed is not stored."""
        universe = self._universe
        members = universe.membership.members_at(now)
        calendar = TradingCalendar(universe.calendar, start=now - _CALENDAR_REACH)
        expected = latest_close(calendar, now)
        if expected is None:
            return None
        stored = MarketStore(self._data).latest_event_times(members)
        if all(found is not None and found >= expected for found in stored.values()):
            return None
        return capture_universe(
            universe, MarketStore(self._data), self._request.market, self._request.pacing
        )

    # Ticking, collecting what it waits for.

    def _settle(self) -> None:
        """Ticks the runs, collects the packages and fill prices their ticks wait for, and
        ticks again, until a pass saves nothing."""
        request = self._request
        span = request.span
        clock = request.pacing.now if span is None else (lambda: span.end)
        inputs = Inputs(
            request.data,
            {request.config.name: request.config},
            {self._universe.name: self._universe},
            clock,
        )
        while True:
            report = tick_runs(inputs, self._select())
            self._failed.update({failure.run: failure.error for failure in report.failures})
            for result in report.ticks:
                self._ticks[(result.run, result.tick.sequence)] = result
            if not self._collect_waiting(report.ticks):
                return

    def _collect_waiting(self, ticks: list[TickResult]) -> bool:
        """Collects each package a tick has none of, then each fill price one waits for;
        whether it saved anything."""
        progress = False
        wanted = {t.tick.as_of for t in ticks if t.outcome is Outcome.NO_PACKAGE}
        for instant in sorted(wanted - self._tried):
            if not self._collect(instant):
                return progress
            progress = True
        unfilled = {t.tick.as_of for t in ticks if t.outcome is Outcome.UNFILLED}
        for instant in sorted(unfilled - self._filled):
            self._filled.add(instant)
            progress |= self._fill(instant)
        return progress

    def _collect(self, instant: datetime) -> bool:
        """Collects the package at the instant; False, with the reason recorded, if it
        could not."""
        self._tried.add(instant)
        known = find_package(self._data, self._universe.name, instant, self._digest)
        try:
            collected = self._collector.collect(instant)
        except COLLECT_ERRORS as error:
            self._problems.append(Problem(f"package {format_instant(instant)}", str(error)))
            return False
        if known is None:
            self._collected.append((instant, collected.package.id))
        else:
            self._reused += 1
        return True

    def _fill(self, instant: datetime) -> bool:
        """Collects the fill prices at the instant if the open has printed; whether it saved
        them."""
        try:
            found = self._collector.fills(instant)
        except COLLECT_ERRORS as error:
            self._problems.append(Problem(f"fill prices {format_instant(instant)}", str(error)))
            return False
        return not isinstance(found, NotYet)
