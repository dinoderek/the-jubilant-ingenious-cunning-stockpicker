"""`sp run create [<experiment>...]`: create the runs the experiments ask for.

Each run the ledger lacks starts now (`stockpicker.runner.runs`); one it
already holds is left as it is, so a repeat creates nothing.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, experiments, reporting
from stockpicker.core.timeutil import format_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.data.capture import Pacing
from stockpicker.runner.runs import check_runs, create_runs


def run_command(pacing: Pacing | None = None) -> Command:
    """The command, starting runs at `pacing`'s clock."""
    paced = pacing or Pacing()

    def run(args: argparse.Namespace, out: TextIO) -> int:
        configs = experiments(args.experiments, args.experiment)
        data = data_dir().ensure()
        try:
            for config in configs.values():
                check_runs(data, config)
        except ConfigError as error:
            raise CommandError(str(error)) from error
        start = paced.now()
        for config in configs.values():
            for plan, new in create_runs(data, config, start):
                state = f"created, starting {format_instant(start)}" if new else "already exists"
                out.write(f"{plan.run} ({plan.spec.kind}): {state}\n")
        return 0

    return Command("run", "create an experiment's runs", _arguments, reporting("run", run))


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="run_action", metavar="<action>", required=True)
    create = actions.add_parser("create", help="create the runs the experiments ask for")
    create.add_argument("experiment", nargs="*", help="only these experiments (default: all)")
    create.add_argument(
        "--experiments",
        type=Path,
        default=Path("experiments"),
        help="the experiments directory (default: experiments)",
    )
