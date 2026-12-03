"""`sp report [<experiment>...]`: each experiment's runs against its baselines.

It reads the ledger alone (`stockpicker.report`): every registered metric's
table, for each experiment with a run in the ledger, or only those named.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, reporting
from stockpicker.ledger.store import Ledger
from stockpicker.report.history import load_histories
from stockpicker.report.registry import metrics
from stockpicker.report.render import render_report


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("experiment", nargs="*", help="only these experiments (default: all)")


def _run(args: argparse.Namespace, out: TextIO) -> int:
    histories = load_histories(Ledger(data_dir(existing=True)))
    if args.experiment:
        have = {history.name for history in histories}
        unknown = [name for name in args.experiment if name not in have]
        if unknown:
            raise CommandError(f"no runs of experiment {unknown[0]!r} in the ledger")
        histories = [history for history in histories if history.name in args.experiment]
    out.write("".join(f"{line}\n" for line in render_report(histories, metrics())))
    return 0


REPORT = Command(
    "report",
    "show each run's equity against the baselines, and token use per tick",
    _arguments,
    reporting("report", _run),
)
