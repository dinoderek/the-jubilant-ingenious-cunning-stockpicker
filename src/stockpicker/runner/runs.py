"""Runs: the ones an experiment config asks for, and creating them in the ledger.

A run's ID comes from its experiment and its spec: `<experiment>.picker.<n>`
for the experiment's picker runs, numbered from 1, and `<experiment>.<name>`
for a baseline. A run is created by its `run` event, at the instant it starts;
its first tick is the first the clock gives at or after that instant. A run is
active while its experiment's config still asks for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from stockpicker.core.config import ExperimentConfig, RunSpec
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import parse_run_id, run_event
from stockpicker.ledger.store import Ledger
from stockpicker.pickers.interface import PickerSetup
from stockpicker.pickers.registry import build_picker


@dataclass(frozen=True)
class PlannedRun:
    """A run an experiment asks for: its ID and the spec it comes from."""

    run: str
    spec: RunSpec


def planned_runs(config: ExperimentConfig) -> list[PlannedRun]:
    """Every run the experiment asks for, in config order; a bad ID is a LedgerError."""
    planned: list[PlannedRun] = []
    for spec in config.run_specs:
        if spec.baseline:
            planned.append(PlannedRun(parse_run_id(f"{config.name}.{spec.name}"), spec))
        else:
            for number in range(1, spec.count + 1):
                run = parse_run_id(f"{config.name}.{spec.name}.{number}")
                planned.append(PlannedRun(run, spec))
    return planned


def active_runs(ledger: Ledger, config: ExperimentConfig) -> list[PlannedRun]:
    """The experiment's runs that the ledger holds."""
    created = set(ledger.runs())
    return [p for p in planned_runs(config) if p.run in created]


def check_runs(data: DataDir, config: ExperimentConfig) -> list[PlannedRun]:
    """The planned runs, once each one's picker builds; else the kind's ConfigError."""
    planned = planned_runs(config)
    for plan in planned:
        build_picker(PickerSetup(plan.run, config, plan.spec, data))
    return planned


def create_runs(
    data: DataDir, config: ExperimentConfig, start: datetime
) -> list[tuple[PlannedRun, bool]]:
    """Creates each run the ledger lacks, starting at `start`; says which were new.

    Every run is checked first (`check_runs`), so an unknown kind or a bad setting
    creates none.
    """
    planned = check_runs(data, config)
    ledger = Ledger(data)
    created = set(ledger.runs())
    results: list[tuple[PlannedRun, bool]] = []
    for plan in planned:
        new = plan.run not in created
        if new:
            ledger.record(
                run_event(
                    plan.run,
                    start,
                    config.portfolio.starting_cash,
                    experiment=config.name,
                    fingerprint=config.fingerprint,
                    kind=plan.spec.kind,
                    baseline=plan.spec.baseline,
                )
            )
        results.append((plan, new))
    return results
