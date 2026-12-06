"""Records of what a stage served, keyed by universe and instant.

A price set and a fill-price record are each filed once for a universe at an
instant, in the partition of that instant, and looked up by those two before any
work is done (`stockpicker.ledger.filed.file_once`). This module holds what both
share: the error, the lookup key, and the readers of a stored record's fields.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol, parse_symbol
from stockpicker.ledger.filed import Match


class ServedError(Exception):
    """A stored record that is not what it should be, or a request that cannot be served."""


def keyed(universe: str, instant: datetime) -> Match:
    """Accepts the record for a universe at an instant."""
    stamp = format_instant(instant)

    def match(record: Mapping[str, Any]) -> bool:
        return record.get("universe") == universe and record.get("instant") == stamp

    return match


def symbols_of(values: object, where: str) -> tuple[Symbol, ...]:
    """The symbols of a stored list."""
    if not isinstance(values, list):
        raise ServedError(f"{where}: expected a list of symbols")
    try:
        return tuple(parse_symbol(str(value)) for value in values)
    except ValueError as error:
        raise ServedError(f"{where}: {error}") from error


def price_of(value: object, where: str) -> Decimal:
    """A stored positive price."""
    try:
        price = Decimal(str(value))
    except ArithmeticError as error:
        raise ServedError(f"{where}: not a number: {value!r}") from error
    if not price.is_finite() or price <= 0:
        raise ServedError(f"{where}: a price must be positive, got {value!r}")
    return price
