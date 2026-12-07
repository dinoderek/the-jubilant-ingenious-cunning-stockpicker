"""Runs: one repeat of one picker configuration on one universe and research setting,
from a start instant.

An experiment asks for `repeats` runs of each picker configuration and one of each
baseline. A run's ID is `content_id` of `<configuration name>-r<repeat>` over the
picker configuration's ID, the universe's name, the research settings' digest, the
start instant and the repeat number (`run_id`), so the same inputs name the same run
and its ledger is reused. A run is created by its `run` event, at its start; its
first tick is the first of the universe's cadence at or after it. The event's data:

    starting_cash  the portfolio rules' starting cash
    experiment     the experiment that created it
    picker         the picker configuration's ID
    name           the configuration's name
    kind           its picker kind
    baseline       whether it is a baseline
    settings       what shapes its decisions (`PickerConfig.describe`)
    portfolio      the portfolio rules it trades under (`Portfolio.to_data`)
    universe       the universe's name
    research       the research settings' digest
    repeat         the repeat number, from 1
    replay         true for a replay run, which walks the saved packages from a past
                   start; false for a live run, which consumes the newest package

A run is active while an experiment on its universe and research settings lists its
picker configuration with at least its repeat number: an edit makes a new
configuration, with new runs, and the old runs stop being ticked and keep their
results; so do the repeats beyond a lowered `repeats`. Experiments that list one
configuration on one universe share its runs from one start.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.config import ExperimentConfig, PickerConfig
from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import content_id
from stockpicker.core.timeutil import format_instant, require_utc
from stockpicker.ledger.events import RUN, Event, LedgerError, run_event
from stockpicker.ledger.store import Ledger
from stockpicker.pickers.interface import PickerSetup
from stockpicker.pickers.registry import build_picker
from stockpicker.universe.definition import UniverseDefinition


@dataclass(frozen=True)
class Run:
    """A run: its ID, its picker configuration, repeat number and start, and whether it is
    a replay run."""

    run: str
    picker: PickerConfig
    repeat: int
    start: datetime
    replay: bool


def run_id(picker: PickerConfig, universe: UniverseDefinition, start: datetime, repeat: int) -> str:
    """The ID of a run of the configuration on the universe from `start`."""
    content = {
        "picker": picker.id,
        "universe": universe.name,
        "research": universe.research.digest(),
        "start": format_instant(require_utc(start, "start")),
        "repeat": repeat,
    }
    return content_id(f"{picker.name}-r{repeat}", content)


def planned_runs(
    config: ExperimentConfig, universe: UniverseDefinition, start: datetime, replay: bool
) -> list[Run]:
    """Every run the experiment asks for from `start`, in config order."""
    return [
        Run(run_id(picker, universe, start, repeat), picker, repeat, start, replay)
        for picker in config.pickers
        for repeat in range(1, picker.repeats + 1)
    ]


def create_runs(
    data: DataDir,
    config: ExperimentConfig,
    universe: UniverseDefinition,
    start: datetime,
    replay: bool,
) -> list[tuple[Run, bool]]:
    """Creates each run of the experiment from `start` that the ledger lacks; says which
    were new (`create_planned`)."""
    return create_planned(data, config, universe, planned_runs(config, universe, start, replay))


def create_planned(
    data: DataDir, config: ExperimentConfig, universe: UniverseDefinition, planned: list[Run]
) -> list[tuple[Run, bool]]:
    """Creates each of the planned runs that the ledger lacks; says which were new.

    Every run's picker is built first, so an unknown kind or a bad setting raises its
    ConfigError and creates none. A run the ledger holds as live is never made a replay
    run, nor the reverse: that raises ValueError."""
    if config.universe != universe.name:
        raise ValueError(f"experiment {config.name} runs on {config.universe}, not {universe.name}")
    for plan in planned:
        build_picker(PickerSetup(plan.run, plan.picker, config.portfolio, data))
    ledger = Ledger(data)
    created = set(ledger.runs())
    results: list[tuple[Run, bool]] = []
    for plan in planned:
        recorded = ledger.events(plan.run, tick=0) if plan.run in created else []
        if recorded and recorded[0].data.get("replay") is not plan.replay:
            kind = "a replay" if plan.replay else "a live"
            raise ValueError(f"run {plan.run} exists, and is not {kind} run")
    for plan in planned:
        new = plan.run not in created
        if new:
            ledger.record(_run_event(plan, config, universe))
        results.append((plan, new))
    return results


def _run_event(plan: Run, config: ExperimentConfig, universe: UniverseDefinition) -> Event:
    return run_event(
        plan.run,
        plan.start,
        config.portfolio.starting_cash,
        experiment=config.name,
        picker=plan.picker.id,
        name=plan.picker.name,
        kind=plan.picker.kind,
        baseline=plan.picker.baseline,
        settings=plan.picker.describe(),
        portfolio=config.portfolio.to_data(),
        universe=universe.name,
        research=universe.research.digest(),
        repeat=plan.repeat,
        replay=plan.replay,
    )


def active_runs(
    ledger: Ledger, config: ExperimentConfig, universe: UniverseDefinition
) -> list[Run]:
    """The runs in the ledger, by ID, of the experiment's picker configurations on its
    universe and research settings, up to each configuration's `repeats`."""
    pickers = {p.id: p for p in config.pickers}
    digest = universe.research.digest()
    active: list[Run] = []
    for run in ledger.runs():
        start = ledger.events(run, tick=0)[0]
        data = start.data
        picker = pickers.get(str(data.get("picker")))
        if picker is None or data.get("universe") != universe.name:
            continue
        if data.get("research") != digest or start.kind != RUN:
            continue
        repeat = _repeat(run, data)
        if repeat <= picker.repeats:
            active.append(Run(run, picker, repeat, start.at, data.get("replay") is True))
    return active


def _repeat(run: str, data: Mapping[str, Any]) -> int:
    repeat = data.get("repeat")
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise LedgerError(f"run {run}: its run event has no repeat number")
    return repeat
