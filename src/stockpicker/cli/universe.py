"""`sp universe show <id>`: a resolved universe's members and the instants it was resolved at.

A universe ID names a set of members, so every instant with the same members shares
it: the command lists each of them.
"""

from __future__ import annotations

import argparse
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, reporting
from stockpicker.core.timeutil import format_instant
from stockpicker.universe.builder import ResolvedUniverse, resolutions
from stockpicker.universe.membership import UniverseError


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="universe_action", metavar="<action>", required=True)
    show = actions.add_parser("show", help="show a resolved universe by its ID")
    show.add_argument("id", help="the resolved universe's ID, such as starter-3f2a91c0")


def _run(args: argparse.Namespace, out: TextIO) -> int:
    try:
        found = resolutions(data_dir(existing=True), args.id)
    except UniverseError as error:
        raise CommandError(str(error)) from error
    if not found:
        raise CommandError(f"no resolved universe {args.id!r}")
    out.write("".join(f"{line}\n" for line in render_universe(found)))
    return 0


def render_universe(found: tuple[ResolvedUniverse, ...]) -> list[str]:
    """The lines of `sp universe show` for every saved answer with one ID."""
    first = found[0]
    return [
        f"universe {first.id}: {first.universe}, {len(first.symbols)} symbols",
        f"symbols: {', '.join(first.symbols)}",
        f"resolved at: {', '.join(format_instant(r.instant) for r in found)}",
    ]


UNIVERSE = Command("universe", "show a resolved universe", _arguments, reporting("universe", _run))
