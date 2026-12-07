"""`sp capture`: fetch each universe's current members into the data directory.

It grows the price archive between collections. With no `--start`, it resumes
from what is stored (`default_start`). Exit status 1 means some symbols were
still missing after the retries; their bars, and every other symbol's, are stored
either way.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.core.datadir import DataDir, resolve_data_dir
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.data.capture import CaptureReport, Pacing, SourceFactory, capture_universe
from stockpicker.data.store import MarketStore
from stockpicker.data.yahoo import YahooSource
from stockpicker.universe.definition import UniverseDefinition, load_universes
from stockpicker.universe.membership import UniverseError


def capture_command(source: SourceFactory = YahooSource, pacing: Pacing | None = None) -> Command:
    """The command, fetching from `source` (Yahoo by default)."""
    paced = pacing or Pacing()

    def run(args: argparse.Namespace, out: TextIO) -> int:
        try:
            chosen = _chosen(args.universes, args.universe)
            store = MarketStore(DataDir(resolve_data_dir()).ensure())
            reports = [capture_universe(u, store, source, paced, args.start) for u in chosen]
        except (ConfigError, UniverseError) as error:
            out.write(f"sp capture: {error}\n")
            return 2
        for universe, report in zip(chosen, reports, strict=True):
            out.write(_summary(universe.name, report))
        return 1 if any(report.missing for report in reports) else 0

    return Command("capture", "fetch market data for the universes", _arguments, run)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--start",
        type=_instant,
        help="backfill from this UTC instant, such as 2025-01-01T00:00:00Z",
    )
    parser.add_argument("--universe", help="only this universe (default: all)")
    parser.add_argument(
        "--universes",
        type=Path,
        default=Path("universes"),
        help="the universes directory (default: universes)",
    )


def _instant(text: str) -> datetime:
    try:
        return parse_instant(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _chosen(root: Path, name: str | None) -> list[UniverseDefinition]:
    universes = load_universes(root)
    if name is None:
        return list(universes.values())
    if name not in universes:
        have = ", ".join(universes) or "none"
        raise ConfigError(f"no universe {name!r} in {root}; have {have}")
    return [universes[name]]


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
