"""`sp`: the harness command line.

A command is a `Command` (from `stockpicker.cli.command`) listed in
`COMMANDS`. To add one, write a module in this package that builds its
`Command`, import it here, and append it to `COMMANDS`.
"""

from __future__ import annotations

import argparse
import sys
from typing import TextIO

from stockpicker.cli.capture import capture_command
from stockpicker.cli.command import Command
from stockpicker.cli.package import PACKAGE
from stockpicker.cli.report import REPORT
from stockpicker.cli.run import run_command
from stockpicker.cli.state import STATE
from stockpicker.cli.tick import tick_command
from stockpicker.cli.universe import UNIVERSE

COMMANDS: tuple[Command, ...] = (
    capture_command(),
    run_command(),
    tick_command(),
    STATE,
    REPORT,
    UNIVERSE,
    PACKAGE,
)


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
