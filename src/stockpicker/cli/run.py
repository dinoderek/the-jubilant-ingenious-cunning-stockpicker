"""`sp run <experiment>`: everything that is due for an experiment, in one call.

It resolves the universe, captures and collects prices and research, creates the runs, ticks
them and records their fills (`stockpicker.runner.orchestrate`), reusing whatever is already
saved, so a repeat does no work and an interrupted call resumes. With `--from` and `--to` it
does the same over a past range, as replay runs.

The call never waits: a tick decided before the open is reported as waiting for it, and the
next call after the open fills it. Exit status 1 means something could not be done, or the
call was refused; 2 means the request itself is wrong, such as an experiment or universe
that cannot be read.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, instant
from stockpicker.collector.collect import CollectError, MarketFactory
from stockpicker.collector.package import PackageError
from stockpicker.core.clock import ClockError
from stockpicker.core.config import ExperimentConfig, load_experiment
from stockpicker.core.records import RecordError
from stockpicker.core.timeutil import format_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.data.capture import CaptureReport, Pacing
from stockpicker.data.served import ServedError
from stockpicker.data.yahoo import YahooSource
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.filed import FiledError
from stockpicker.runner.orchestrate import Request, Span, Summary, run_experiment
from stockpicker.runner.tick import Outcome, RunnerError, TickResult
from stockpicker.universe.definition import UniverseDefinition, load_universe
from stockpicker.universe.membership import UniverseError

_REFUSED = (
    RunnerError,
    CollectError,
    UniverseError,
    ClockError,
    ConfigError,
    LedgerError,
    RecordError,
    PackageError,
    ServedError,
    FiledError,
)
"""What stops a call, for a reason the operator can act on."""


def run_command(market: MarketFactory = YahooSource, pacing: Pacing | None = None) -> Command:
    """The command, reading bars, opening prices and earnings dates from `market` (Yahoo by
    default) and the time from `pacing`."""
    paced = pacing or Pacing()

    def run(args: argparse.Namespace, out: TextIO) -> int:
        try:
            config, universe = _load(args)
            span = _span(args.start, args.end)
        except (ConfigError, UniverseError, CommandError) as error:
            sys.stderr.write(f"sp run: {error}\n")
            return 2
        request = Request(data_dir(), config, universe, market, paced, span)
        try:
            summary = run_experiment(request)
        except _REFUSED as error:
            sys.stderr.write(f"sp run: {error}\n")
            return 1
        out.write("".join(f"{line}\n" for line in render_summary(summary)))
        for problem in summary.problems:
            sys.stderr.write(f"sp run: {problem.where}: {problem.error}\n")
        return 1 if summary.problems else 0

    return Command("run", "do everything due for an experiment", _arguments, run)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("experiment", help="the experiment's directory name")
    parser.add_argument(
        "--from",
        dest="start",
        type=instant,
        help="replay from this UTC instant, such as 2026-12-01T00:00:00Z; needs --to",
    )
    parser.add_argument(
        "--to",
        dest="end",
        type=instant,
        help="replay up to this UTC instant, included; needs --from",
    )
    parser.add_argument(
        "--experiments",
        type=Path,
        default=Path("experiments"),
        help="the experiments directory (default: experiments)",
    )
    parser.add_argument(
        "--universes",
        type=Path,
        default=Path("universes"),
        help="the universes directory (default: universes)",
    )


def _load(args: argparse.Namespace) -> tuple[ExperimentConfig, UniverseDefinition]:
    directory = args.experiments / args.experiment
    if not directory.is_dir():
        raise ConfigError(f"no experiment {args.experiment!r} in {args.experiments}")
    config = load_experiment(directory)
    universe = args.universes / config.universe
    if not universe.is_dir():
        raise ConfigError(
            f"experiment {config.name} runs on universe {config.universe!r}, which is not in"
            f" {args.universes}"
        )
    return config, load_universe(universe)


def _span(start: datetime | None, end: datetime | None) -> Span | None:
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise CommandError("--from and --to go together")
    return Span(start, end)


def render_summary(summary: Summary) -> list[str]:
    """The lines `sp run` prints: what it concerned, what it saved, and each tick's state."""
    stamp = format_instant(summary.at)
    if summary.span is None:
        head = f"experiment {summary.experiment}, live, as of {stamp}"
    else:
        span = summary.span
        head = (
            f"experiment {summary.experiment}, replay from {format_instant(span.start)}"
            f" to {format_instant(span.end)}"
        )
    lines = [head, f"runs: {summary.runs}, {summary.started} new"]
    if summary.captured is not None:
        lines.append(_capture(summary.captured))
    if summary.collected or summary.reused:
        lines.append(f"packages: {len(summary.collected)} collected, {summary.reused} reused")
        lines += [f"  {format_instant(at)} {package}" for at, package in summary.collected]
    by_instant: dict[datetime, list[TickResult]] = {}
    for result in summary.ticks:
        by_instant.setdefault(result.tick.as_of, []).append(result)
    lines += [f"tick {format_instant(at)}: {_tick(found)}" for at, found in by_instant.items()]
    if summary.idle:
        lines.append("nothing to do")
    return lines


def _capture(report: CaptureReport) -> str:
    return (
        f"capture: {len(report.symbols)} symbols, wrote {report.written.bars} bars and"
        f" {report.written.actions} corporate actions"
    )


def _tick(results: list[TickResult]) -> str:
    """One tick's line: how many runs are in each state, then the fills."""
    states = Counter(result.outcome for result in results)
    parts = [f"{len(results)} runs"]
    for outcome, label in _LABELS:
        if states[outcome]:
            parts.append(f"{states[outcome]} {label}")
    opens = {r.session_open for r in results if r.outcome is Outcome.UNFILLED and r.session_open}
    if opens:
        parts.append(f"fills at the open, {', '.join(sorted(format_instant(o) for o in opens))}")
    held = sum(1 for result in results if result.error)
    if held:
        parts.append(f"{held} held after a picker error")
    fills = sum(result.fills for result in results)
    rejected = sum(result.rejections for result in results)
    if states[Outcome.FILLED]:
        parts.append(f"{fills} fills, {rejected} rejected orders")
    return ", ".join(parts)


_LABELS = (
    (Outcome.FILLED, "filled"),
    (Outcome.UNFILLED, "decided, not yet filled"),
    (Outcome.SKIPPED, "skipped, past the decision window"),
    (Outcome.NO_PACKAGE, "waiting for a package"),
)
