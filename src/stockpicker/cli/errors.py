"""Turning a command's expected failures into a message and exit status 1."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime
from typing import TextIO

from stockpicker.core.records import RecordError
from stockpicker.core.timeutil import parse_instant
from stockpicker.ledger.events import LedgerError

Action = Callable[[argparse.Namespace, TextIO], int]


def reporting(name: str, action: Action) -> Action:
    """Runs the action; a ledger, record or value error prints `sp <name>: <message>` instead."""

    def run(args: argparse.Namespace, out: TextIO) -> int:
        try:
            return action(args, out)
        except (LedgerError, RecordError, ValueError) as error:
            sys.stderr.write(f"sp {name}: {error}\n")
            return 1

    return run


def instant(text: str) -> datetime:
    """An argparse type: an instant written like `2026-12-03T21:15:00Z`."""
    try:
        return parse_instant(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
