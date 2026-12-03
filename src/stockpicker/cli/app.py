"""`sp`: the harness command line.

A command is a `Command` in `COMMANDS`. To add one, write a module in this
package that builds its `Command`, and append it to `COMMANDS`.
"""

from __future__ import annotations

import argparse
import sys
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


COMMANDS: tuple[Command, ...] = ()


def parser(commands: tuple[Command, ...]) -> argparse.ArgumentParser:
    """The argument parser, with one subparser per command."""
    root = argparse.ArgumentParser(
        prog="sp", description="Run and compare AI stock-picking experiments."
    )
    subparsers = root.add_subparsers(dest="command", metavar="<command>", required=True)
    for command in commands:
        sub = subparsers.add_parser(command.name, help=command.help)
        command.arguments(sub)
    return root


def main(
    argv: list[str] | None = None,
    commands: tuple[Command, ...] = COMMANDS,
    out: TextIO | None = None,
) -> int:
    """Runs one command; with none it prints the usage."""
    args = sys.argv[1:] if argv is None else argv
    stream = out or sys.stdout
    built = parser(commands)
    if not args:
        built.print_help(stream)
        return 0
    parsed = built.parse_args(args)
    chosen = next(c for c in commands if c.name == parsed.command)
    return chosen.run(parsed, stream)
