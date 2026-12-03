"""`Command`: one `sp` subcommand.

A command module imports `Command` from here and builds one; `app.py`
imports that module and lists its command in `COMMANDS`.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO


@dataclass(frozen=True)
class Command:
    """One `sp` subcommand: its name, help line, arguments and action."""

    name: str
    help: str
    arguments: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace, TextIO], int]
