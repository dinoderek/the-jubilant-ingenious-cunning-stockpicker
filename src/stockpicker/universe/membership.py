"""A universe's membership file: who was in it, from when, and since when it is known.

`members.toml` holds `valid_from`, the instant from which the file answers, and
`members`, one row per symbol: its `symbol`, the instant it `joined` and, if it
has, the instant it `left`. A symbol is a member at T when `joined <= T < left`.
An instant before `valid_from` is refused: the file does not say who was in
the universe then.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from stockpicker.core.timeutil import format_instant, require_utc
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.core.types import Symbol, parse_symbol

MEMBERS_FILE = "members.toml"


class UniverseError(Exception):
    """A universe question that has no answer, such as an instant before valid-from."""


@dataclass(frozen=True)
class Member:
    """One symbol's membership: from `joined`, up to `left` if it has left."""

    symbol: Symbol
    joined: datetime
    left: datetime | None

    def at(self, instant: datetime) -> bool:
        """Whether the symbol is a member at the instant."""
        return self.joined <= instant and (self.left is None or instant < self.left)


@dataclass(frozen=True)
class Membership:
    """A membership file, loaded."""

    valid_from: datetime
    members: tuple[Member, ...]

    def members_at(self, instant: datetime) -> tuple[Symbol, ...]:
        """The symbols that are members at the instant, in file order.

        Raises UniverseError for an instant before `valid_from`.
        """
        require_utc(instant, "instant")
        if instant < self.valid_from:
            raise UniverseError(
                f"{format_instant(instant)} is before the membership's valid-from"
                f" {format_instant(self.valid_from)}"
            )
        return tuple(member.symbol for member in self.members if member.at(instant))


def load_membership(path: Path) -> Membership:
    """Loads a membership file strictly: a missing, unknown or mistyped key is a ConfigError."""
    if not path.is_file():
        raise ConfigError(f"{path}: missing; a universe directory needs {MEMBERS_FILE}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from error
    top = Table(data, path)
    valid_from = top.instant("valid_from")
    members: list[Member] = []
    seen: set[Symbol] = set()
    for row in top.tables("members"):
        member = _member(row, valid_from)
        if member.symbol in seen:
            raise row.fail("symbol", f"{member.symbol} has more than one row")
        seen.add(member.symbol)
        members.append(member)
    top.done()
    return Membership(valid_from=valid_from, members=tuple(members))


def _member(row: Table, valid_from: datetime) -> Member:
    try:
        symbol = parse_symbol(row.text("symbol"))
    except ValueError as error:
        raise row.fail("symbol", str(error)) from error
    joined = row.instant("joined")
    if joined < valid_from:
        raise row.fail("joined", "is before valid_from")
    left = row.instant("left") if "left" in row else None
    if left is not None and left <= joined:
        raise row.fail("left", "must be after joined")
    row.done()
    return Member(symbol=symbol, joined=joined, left=left)
