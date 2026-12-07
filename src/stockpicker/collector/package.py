"""Packages: the manifest naming what a universe's tick serves, saved once.

A package names a resolved universe, the price set and the research set at one of
the universe's tick instants, under the universe's research settings. It exists only
once all three do: `file_package` takes the three saved records. It is immutable: a
universe, instant and research settings already packaged return the saved manifest
and write nothing. Its ID is `content_id` of the universe's name over the three IDs.
Schema 1, one record in `packages/`, filed in the partition of its instant:

    schema        1
    universe      the universe's name
    instant       the tick instant, the cutoff
    settings      `ResearchSettings.digest` of the research settings
    id            the package's ID
    universe_id   the resolved universe's ID
    price_set     the price set's ID
    research_set  the research set's ID
    symbols       every symbol the price set covers, sorted
    held          those of them that are not the universe's members, sorted

The price set is found by universe and instant, the research set by universe,
instant and settings: the manifest holds all three keys. A package's held symbols are
those of the packages saved before its price set, so a universe's instants are
collected oldest first; `lacking_after` finds a later package an earlier instant
would leave short.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import content_id
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Symbol, parse_symbol
from stockpicker.data.priceset import PriceSet
from stockpicker.ledger.filed import PACKAGES, FiledRecord, Match, file_once, find_filed, find_where
from stockpicker.research.researchset import ResearchSet
from stockpicker.universe.builder import ResolvedUniverse

SCHEMA = 1


class PackageError(Exception):
    """A stored package that is not what it should be, or parts that do not belong together."""


@dataclass(frozen=True)
class Package:
    """A saved package manifest."""

    pointer: str
    universe: str
    instant: datetime
    settings: str
    id: str
    universe_id: str
    price_set: str
    research_set: str
    symbols: tuple[Symbol, ...]
    held: tuple[Symbol, ...]


def package_id(name: str, universe_id: str, price_set: str, research_set: str) -> str:
    """The ID of a package of these three records."""
    return content_id(
        name, {"universe": universe_id, "prices": price_set, "research": research_set}
    )


def file_package(
    data: DataDir, universe: ResolvedUniverse, prices: PriceSet, research: ResearchSet
) -> Package:
    """The saved package of the three records, saving it first if new.

    Raises PackageError if they are not of the same universe and instant.
    """
    keys = {(r.universe, r.instant) for r in (universe, prices, research)}
    ids = {universe.id, prices.universe_id, research.universe_id}
    if len(keys) != 1 or len(ids) != 1:
        raise PackageError(
            "a package's universe, price set and research set must be of one"
            " resolved universe at one instant"
        )
    record: dict[str, Any] = {
        "schema": SCHEMA,
        "universe": universe.universe,
        "instant": format_instant(universe.instant),
        "settings": research.settings,
        "id": package_id(universe.universe, universe.id, prices.id, research.id),
        "universe_id": universe.id,
        "price_set": prices.id,
        "research_set": research.id,
        "symbols": list(prices.symbols),
        "held": [s for s in prices.symbols if s not in universe.symbols],
    }
    key = _match(universe.universe, universe.instant, research.settings)
    return _package(file_once(data, PACKAGES, universe.instant, record, key))


def find_package(data: DataDir, universe: str, instant: datetime, settings: str) -> Package | None:
    """The saved package of a universe at an instant under research settings with this
    digest, if there is one."""
    found = find_filed(
        data, PACKAGES, require_utc(instant, "instant"), _match(universe, instant, settings)
    )
    return None if found is None else _package(found)


def package_by_id(data: DataDir, package: str) -> Package | None:
    """The saved package with this ID, if there is one."""
    found = find_where(data, PACKAGES, "id", package)
    return _package(found[0]) if found else None


def held_before(data: DataDir, universe: str, instant: datetime) -> tuple[Symbol, ...]:
    """Every symbol a package of the universe at an earlier instant priced, sorted."""
    return _union(p.symbols for p in packages_of(data, universe) if p.instant < instant)


def lacking_after(
    data: DataDir, universe: str, instant: datetime, symbols: Iterable[Symbol]
) -> dict[datetime, tuple[Symbol, ...]]:
    """Per later package of the universe that prices none of some of `symbols`, those
    symbols: what a package at `instant` pricing them would leave a later one unable to
    value."""
    wanted = set(symbols)
    lacking: dict[datetime, tuple[Symbol, ...]] = {}
    for package in packages_of(data, universe):
        gone = wanted - set(package.symbols)
        if package.instant > instant and gone:
            lacking[package.instant] = tuple(sorted(gone))
    return lacking


def packages_of(data: DataDir, universe: str) -> list[Package]:
    """Every saved package of the universe, in filing order."""
    return [_package(f) for f in find_where(data, PACKAGES, "universe", universe)]


def _union(groups: Iterable[Iterable[Symbol]]) -> tuple[Symbol, ...]:
    return tuple(sorted({symbol for group in groups for symbol in group}))


def _match(universe: str, instant: datetime, settings: str) -> Match:
    stamp = format_instant(instant)

    def match(record: Mapping[str, Any]) -> bool:
        return (
            record.get("universe") == universe
            and record.get("instant") == stamp
            and record.get("settings") == settings
        )

    return match


def _package(filed: FiledRecord) -> Package:
    record = filed.record
    try:
        if record["schema"] != SCHEMA:
            raise ValueError(f"unknown package schema {record['schema']!r}")
        return Package(
            pointer=filed.pointer,
            universe=str(record["universe"]),
            instant=parse_instant(str(record["instant"])),
            settings=str(record["settings"]),
            id=str(record["id"]),
            universe_id=str(record["universe_id"]),
            price_set=str(record["price_set"]),
            research_set=str(record["research_set"]),
            symbols=tuple(parse_symbol(str(s)) for s in record["symbols"]),
            held=tuple(parse_symbol(str(s)) for s in record["held"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PackageError(f"{filed.pointer}: not a package: {error}") from error
