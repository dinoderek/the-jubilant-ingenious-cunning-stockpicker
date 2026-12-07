"""What `sp` commands share: error reporting, instant arguments and the data directory.

A command wraps its action in `reporting`, so an expected failure prints
`sp <name>: <message>` and exits 1, while a bug keeps its traceback.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime
from typing import TextIO

from stockpicker.core.datadir import ENV_VAR, DataDir, resolve_data_dir
from stockpicker.core.records import RecordError
from stockpicker.core.timeutil import parse_instant
from stockpicker.ledger.events import LedgerError

Action = Callable[[argparse.Namespace, TextIO], int]


class CommandError(Exception):
    """A command cannot do what was asked, for a reason the user can fix."""


def reporting(name: str, action: Action) -> Action:
    """Runs the action; a command, ledger or record error prints `sp <name>: <message>`."""

    def run(args: argparse.Namespace, out: TextIO) -> int:
        try:
            return action(args, out)
        except (CommandError, LedgerError, RecordError) as error:
            sys.stderr.write(f"sp {name}: {error}\n")
            return 1

    return run


def instant(text: str) -> datetime:
    """An argparse type: an instant written like `2026-12-03T21:15:00Z`."""
    try:
        return parse_instant(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def data_dir(*, existing: bool = False) -> DataDir:
    """The data directory `$STOCKPICKER_DATA` names; a bad value is a CommandError.

    With `existing`, a directory that is not there is a CommandError too, so a command
    that only reads never creates one at a mistyped path.
    """
    try:
        data = DataDir(resolve_data_dir())
    except ValueError as error:
        raise CommandError(str(error)) from error
    if existing and not data.root.is_dir():
        raise CommandError(f"no data directory at {data.root}; set ${ENV_VAR}")
    return data
