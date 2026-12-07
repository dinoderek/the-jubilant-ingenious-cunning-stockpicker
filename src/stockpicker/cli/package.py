"""`sp package show <id>`: a package's universe, price set, research set and fill prices."""

from __future__ import annotations

import argparse
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, reporting
from stockpicker.collector.package import Package, PackageError, package_by_id
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.data.fills import find_fill_prices
from stockpicker.data.priceset import find_price_set
from stockpicker.data.served import ServedError
from stockpicker.research.researchset import ResearchSetError, find_research_set
from stockpicker.universe.builder import find_resolved
from stockpicker.universe.membership import UniverseError

_INDENT = "  "


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="package_action", metavar="<action>", required=True)
    show = actions.add_parser("show", help="show a package by its ID")
    show.add_argument("id", help="the package's ID, such as starter-3f2a91c0")


def _run(args: argparse.Namespace, out: TextIO) -> int:
    data = data_dir(existing=True)
    try:
        package = package_by_id(data, args.id)
        if package is None:
            raise CommandError(f"no package {args.id!r}")
        lines = render_package(data, package)
    except (PackageError, ServedError, ResearchSetError, UniverseError) as error:
        raise CommandError(str(error)) from error
    out.write("".join(f"{line}\n" for line in lines))
    return 0


def render_package(data: DataDir, package: Package) -> list[str]:
    """The lines of `sp package show`: the manifest, then what each record it names holds."""
    at = format_instant(package.instant)
    universe = find_resolved(data, package.universe, package.instant)
    prices = find_price_set(data, package.universe, package.instant)
    research = find_research_set(data, package.universe, package.instant, package.settings)
    if universe is None or prices is None or research is None:
        raise CommandError(f"{package.pointer}: a record the package names is not saved")
    found = (universe.id, prices.id, research.id)
    if found != (package.universe_id, package.price_set, package.research_set):
        raise CommandError(f"{package.pointer}: the saved records are not the ones it names")
    lines = [
        f"package {package.id}: {package.universe} at {at}",
        f"universe {universe.id}: {', '.join(universe.symbols)}",
        f"price set {prices.id}: {len(prices.symbols)} symbols",
        f"{_INDENT}held: {_listed(package.held)}",
        f"{_INDENT}missing: {_listed(prices.missing)}",
        f"research set {research.id}: feeds of {len(research.ticks)} ticks,"
        f" {len(research.company_files)} company files, {len(research.drops)} items dropped",
        f"{_INDENT}withheld: {_listed(research.withheld)}",
        f"{_INDENT}gaps: {len(research.gaps) or 'none'}",
    ]
    lines += [
        f"{_INDENT * 2}{gap.product} {gap.subject} at {format_instant(gap.instant)}:"
        f" {gap.outcome}: {gap.reason}"
        for gap in research.gaps
    ]
    fills = find_fill_prices(data, package.universe, package.instant)
    if fills is None:
        lines.append("fill prices: not saved yet")
    else:
        opened = format_instant(fills.session_open)
        lines += [
            f"fill prices: the session opening {opened}, from {fills.source}",
            f"{_INDENT}missing: {_listed(fills.missing)}",
        ]
    return lines


def _listed(symbols: tuple[str, ...]) -> str:
    return ", ".join(symbols) or "none"


PACKAGE = Command("package", "show a package", _arguments, reporting("package", _run))
