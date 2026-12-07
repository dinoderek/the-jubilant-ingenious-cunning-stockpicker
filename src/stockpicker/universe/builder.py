"""The universe builder: which symbols were in a universe at an instant, saved once.

A builder answers for one universe (`Builder`); `MembershipBuilder` answers
from the universe's membership file, and other builders can stand behind the
same interface. `resolve` saves each answer as an immutable record in
`universes/`, filed in the partition of its instant, and looks there first: a
universe and instant already resolved return the saved record and write
nothing, even if the membership file has changed since. Schema 1:

    schema    1
    universe  the universe's name
    instant   the instant resolved
    id        the universe ID: its name and its sorted symbols (`universe_id`)
    symbols   the members at the instant, sorted

The ID depends only on the name and the symbols, so every instant with the
same members shares it, and a change of members gives a new one; `resolutions`
lists every answer with an ID.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import content_id
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Symbol, parse_symbol
from stockpicker.ledger.filed import (
    UNIVERSES,
    FiledRecord,
    Match,
    file_once,
    find_filed,
    find_where,
)
from stockpicker.universe.definition import UniverseDefinition
from stockpicker.universe.membership import Membership, UniverseError

SCHEMA = 1


class Builder(Protocol):
    """Answers which symbols were in one universe at an instant."""

    @property
    def name(self) -> str:
        """The universe's name."""
        ...

    def members_at(self, instant: datetime) -> tuple[Symbol, ...]:
        """The members at the instant; raises UniverseError if it has no answer."""
        ...


@dataclass(frozen=True)
class MembershipBuilder:
    """A builder that answers from a membership file."""

    name: str
    membership: Membership

    @classmethod
    def of(cls, definition: UniverseDefinition) -> MembershipBuilder:
        """The builder for a universe definition."""
        return cls(definition.name, definition.membership)

    def members_at(self, instant: datetime) -> tuple[Symbol, ...]:
        """The membership file's members at the instant."""
        return self.membership.members_at(instant)


@dataclass(frozen=True)
class ResolvedUniverse:
    """A saved answer: a universe's members at an instant, with its ID and pointer."""

    pointer: str
    universe: str
    instant: datetime
    id: str
    symbols: tuple[Symbol, ...]


def universe_id(name: str, symbols: Iterable[Symbol]) -> str:
    """The ID of a universe with these members: the same set always gives the same ID."""
    return content_id(name, {"symbols": sorted(symbols)})


def resolve(data: DataDir, builder: Builder, instant: datetime) -> ResolvedUniverse:
    """The saved answer for the builder's universe at the instant, saving it first if new.

    Raises UniverseError if the builder has no answer, or the universe has no members then.
    """
    found = find_resolved(data, builder.name, instant)
    if found is not None:
        return found
    symbols = tuple(sorted(builder.members_at(instant)))
    if not symbols:
        raise UniverseError(f"universe {builder.name} has no members at {format_instant(instant)}")
    record = {
        "schema": SCHEMA,
        "universe": builder.name,
        "instant": format_instant(instant),
        "id": universe_id(builder.name, symbols),
        "symbols": list(symbols),
    }
    filed = file_once(data, UNIVERSES, instant, record, _key(builder.name, instant))
    return _resolved(filed)


def find_resolved(data: DataDir, name: str, instant: datetime) -> ResolvedUniverse | None:
    """The saved answer for a universe at an instant, if it was resolved."""
    found = find_filed(data, UNIVERSES, require_utc(instant, "instant"), _key(name, instant))
    return None if found is None else _resolved(found)


def resolutions(data: DataDir, universe_id: str) -> tuple[ResolvedUniverse, ...]:
    """Every saved answer with this universe ID, by instant: the same members at
    each of their instants."""
    found = (_resolved(f) for f in find_where(data, UNIVERSES, "id", universe_id))
    return tuple(sorted(found, key=lambda resolved: resolved.instant))


def _key(name: str, instant: datetime) -> Match:
    stamp = format_instant(instant)

    def match(record: Mapping[str, Any]) -> bool:
        return record.get("universe") == name and record.get("instant") == stamp

    return match


def _resolved(filed: FiledRecord) -> ResolvedUniverse:
    record = filed.record
    try:
        if record["schema"] != SCHEMA:
            raise ValueError(f"unknown resolved-universe schema {record['schema']!r}")
        symbols = record["symbols"]
        if not isinstance(symbols, list):
            raise TypeError("symbols must be a list")
        return ResolvedUniverse(
            pointer=filed.pointer,
            universe=str(record["universe"]),
            instant=parse_instant(str(record["instant"])),
            id=str(record["id"]),
            symbols=tuple(parse_symbol(str(s)) for s in symbols),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise UniverseError(f"{filed.pointer}: not a resolved universe: {error}") from error
