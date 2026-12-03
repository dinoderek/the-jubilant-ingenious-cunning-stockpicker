"""What the report reads: each experiment's runs and their events, from the ledger alone.

A run belongs to the experiment its `run` event names (`experiment`), and is a
baseline if that event says so (`baseline`); a run whose event names no
experiment is grouped under `UNNAMED`. The report never calls a market-data
source or a model.

Equity is a run's starting cash at its start, then each `valuation` event's
total. Picker tokens are each `session` event's `tokens`. Researcher tokens are
each `research-set` event's refreshes' `tokens`: every run of an experiment
ticking at one instant records the same set, so a set, told apart by its
`as_of`, counts once per experiment.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.types import Money
from stockpicker.ledger.events import (
    RESEARCH_SET,
    RUN,
    SESSION,
    VALUATION,
    Event,
    LedgerError,
    read_money,
)
from stockpicker.ledger.store import Ledger

UNNAMED = "(no experiment)"
_COUNTS = ("input", "output", "cache_creation", "cache_read")


@dataclass(frozen=True)
class RunHistory:
    """One run's events, in ledger order, beginning with its `run` event."""

    run: str
    events: tuple[Event, ...]

    def __post_init__(self) -> None:
        if not self.events or (self.events[0].tick, self.events[0].kind) != (0, RUN):
            raise LedgerError(f"run {self.run}'s events must begin with its run event")

    @property
    def experiment(self) -> str:
        """The experiment its run event names, or `UNNAMED`."""
        name = self.events[0].data.get("experiment")
        return name if isinstance(name, str) and name else UNNAMED

    @property
    def baseline(self) -> bool:
        """Whether its run event marks it a baseline."""
        return self.events[0].data.get("baseline") is True

    @property
    def kind(self) -> str | None:
        """Its picker kind, if its run event names one."""
        kind = self.events[0].data.get("kind")
        return kind if isinstance(kind, str) else None

    @property
    def starting_cash(self) -> Money:
        """The cash it started with."""
        return read_money(self.events[0].data, "starting_cash")

    def of_kind(self, kind: str) -> list[Event]:
        """Its events of one kind, in order."""
        return [event for event in self.events if event.kind == kind]


@dataclass(frozen=True)
class ExperimentHistory:
    """One experiment's runs: picker runs by ID, then baselines by ID."""

    name: str
    runs: tuple[RunHistory, ...]

    @property
    def pickers(self) -> tuple[RunHistory, ...]:
        """Its runs that are not baselines."""
        return tuple(run for run in self.runs if not run.baseline)

    @property
    def baselines(self) -> tuple[RunHistory, ...]:
        """Its baseline runs."""
        return tuple(run for run in self.runs if run.baseline)


def load_histories(ledger: Ledger) -> list[ExperimentHistory]:
    """Every experiment with a run in the ledger, by name, each with its runs."""
    grouped: dict[str, list[RunHistory]] = {}
    for run in ledger.runs():
        history = RunHistory(run, tuple(ledger.events(run)))
        grouped.setdefault(history.experiment, []).append(history)
    return [
        ExperimentHistory(name, tuple(sorted(runs, key=lambda r: (r.baseline, r.run))))
        for name, runs in sorted(grouped.items())
    ]


@dataclass(frozen=True)
class Point:
    """A run's equity at an instant: None while a holding had no price."""

    at: datetime
    total: Money | None


def equity_series(run: RunHistory) -> list[Point]:
    """The run's starting cash at its start, then each valuation's total, in order."""
    points = [Point(run.events[0].at, run.starting_cash)]
    for event in run.of_kind(VALUATION):
        total = event.data.get("total")
        points.append(Point(event.at, None if total is None else read_money(event.data, "total")))
    return points


@dataclass(frozen=True)
class TokenUse:
    """Model sessions and their tokens: fresh input, output, cache writes and cache reads."""

    sessions: int = 0
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0

    def __add__(self, other: TokenUse) -> TokenUse:
        return TokenUse(
            self.sessions + other.sessions,
            self.input + other.input,
            self.output + other.output,
            self.cache_creation + other.cache_creation,
            self.cache_read + other.cache_read,
        )

    @classmethod
    def read(cls, tokens: Any, sessions: int) -> TokenUse:
        """`sessions` sessions that used the counts in a recorded `tokens` object."""
        if not isinstance(tokens, Mapping):
            raise LedgerError(f"tokens must be an object, got {tokens!r}")
        if not all(_count(tokens.get(name)) for name in _COUNTS):
            raise LedgerError(f"token counts must be whole numbers, got {dict(tokens)!r}")
        fresh, output, written, read = (int(tokens[name]) for name in _COUNTS)
        return cls(sessions, fresh, output, written, read)


def picker_tokens(run: RunHistory) -> dict[datetime, TokenUse]:
    """The run's model sessions and tokens at each tick that recorded a `session` event."""
    used: dict[datetime, TokenUse] = {}
    for event in run.of_kind(SESSION):
        use = TokenUse.read(event.data.get("tokens"), _number(event.data.get("attempts")))
        used[event.at] = used.get(event.at, TokenUse()) + use
    return used


def research_tokens(experiment: ExperimentHistory) -> dict[datetime, TokenUse]:
    """The experiment's researcher sessions and tokens at each tick that refreshed a
    dossier, each research set counted once."""
    seen: set[str] = set()
    used: dict[datetime, TokenUse] = {}
    sets = sorted(
        (event for run in experiment.runs for event in run.of_kind(RESEARCH_SET)),
        key=lambda event: event.at,
    )
    for event in sets:
        fixed = str(event.data.get("as_of"))
        refreshes = event.data.get("refreshes")
        if fixed in seen or not refreshes:
            continue
        seen.add(fixed)
        for refresh in _objects(refreshes):
            use = TokenUse.read(refresh.get("tokens"), len(_objects(refresh.get("sessions"))))
            used[event.at] = used.get(event.at, TokenUse()) + use
    return used


def _objects(value: Any) -> Sequence[Mapping[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise LedgerError(f"expected a list of objects, got {value!r}")
    return value


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _number(value: Any) -> int:
    if not _count(value):
        raise LedgerError(f"a session count must be a whole number, got {value!r}")
    return int(value)
