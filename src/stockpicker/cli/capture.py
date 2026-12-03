"""`sp capture`: fetch an experiment's universe into the data directory.

With no `--start`, it resumes from what is stored (`default_start`). Exit status
1 means some symbols were still missing after the retries; their bars, and every
other symbol's, are stored either way.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.config import ExperimentConfig, load_experiments
from stockpicker.core.datadir import DataDir, resolve_data_dir
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.data.capture import Capture, CaptureReport, Pacing, default_start
from stockpicker.data.source import Source
from stockpicker.data.store import MarketStore
from stockpicker.data.yahoo import YahooSource

SourceFactory = Callable[[TradingCalendar], Source]
# The calendar reaches a week before the start: a bar's label can precede its close.
_CALENDAR_MARGIN = timedelta(days=7)


def capture_command(source: SourceFactory = YahooSource, pacing: Pacing | None = None) -> Command:
    """The command, fetching from `source` (Yahoo by default)."""
    paced = pacing or Pacing()

    def run(args: argparse.Namespace, out: TextIO) -> int:
        try:
            configs = _chosen(args.experiments, args.experiment)
        except ConfigError as error:
            out.write(f"sp capture: {error}\n")
            return 2
        store = MarketStore(DataDir(resolve_data_dir()).ensure())
        reports = [_capture(config, store, args.start, source, paced) for config in configs]
        for config, report in zip(configs, reports, strict=True):
            out.write(_summary(config.name, report))
        return 1 if any(report.missing for report in reports) else 0

    return Command("capture", "fetch market data for the universe", _arguments, run)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--start",
        type=_instant,
        help="backfill from this UTC instant, such as 2025-01-01T00:00:00Z",
    )
    parser.add_argument("--experiment", help="only this experiment's universe (default: all)")
    parser.add_argument(
        "--experiments",
        type=Path,
        default=Path("experiments"),
        help="the experiments directory (default: experiments)",
    )


def _instant(text: str) -> datetime:
    try:
        return parse_instant(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _chosen(root: Path, name: str | None) -> list[ExperimentConfig]:
    configs = load_experiments(root)
    if name is None:
        return list(configs.values())
    if name not in configs:
        raise ConfigError(f"no experiment {name!r} in {root}; have {', '.join(configs) or 'none'}")
    return [configs[name]]


def _capture(
    config: ExperimentConfig,
    store: MarketStore,
    start: datetime | None,
    source: SourceFactory,
    pacing: Pacing,
) -> CaptureReport:
    symbols = config.universe.symbols
    begin = start or default_start(store, symbols, pacing.now(), config.capture.lookback)
    calendar = TradingCalendar(config.universe.calendar, start=begin - _CALENDAR_MARGIN)
    capture = Capture(source(calendar), store, calendar, config.capture, pacing)
    return capture.run(symbols, begin)


def _summary(name: str, report: CaptureReport) -> str:
    attempts = "attempt" if report.attempts == 1 else "attempts"
    lines = [
        f"{name}: {len(report.symbols)} symbols from {report.source} since "
        f"{format_instant(report.start)}, {report.attempts} {attempts}",
        f"  wrote {report.written.bars} bars and {report.written.actions} corporate actions;"
        f" rejected {report.rejected} rows",
    ]
    if report.missing and report.expected is not None:
        lines.append(
            f"  missing (no bar for the session closing {format_instant(report.expected)}): "
            + ", ".join(report.missing)
        )
    else:
        lines.append("  missing: none")
    return "\n".join(lines) + "\n"
