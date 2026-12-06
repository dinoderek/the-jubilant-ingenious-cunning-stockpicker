"""A strict reader for one TOML table: typed required keys, and no unknown keys.

Every problem raises `ConfigError` naming the file, the dotted key and what was
expected, so a config author sees which line to fix.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from stockpicker.core.timeutil import parse_duration, parse_instant


class ConfigError(Exception):
    """A config file or directory that cannot be used."""


class Table:
    """The keys of one TOML table; each key is read once, and `done` rejects the rest."""

    def __init__(self, data: Mapping[str, Any], source: Path, path: str = ""):
        self._data = data
        self._source = source
        self._path = path
        self._read: set[str] = set()

    @property
    def source(self) -> Path:
        """The file the table came from."""
        return self._source

    @property
    def path(self) -> str:
        """The table's dotted key, empty for the top level."""
        return self._path

    def __contains__(self, key: str) -> bool:
        """Whether the table holds the key: for reading a key that may be left out."""
        return key in self._data

    def fail(self, key: str, problem: str) -> ConfigError:
        """A ConfigError for a key of this table."""
        dotted = f"{self._path}.{key}" if self._path else key
        return ConfigError(f"{self._source}: {dotted}: {problem}")

    def _take(self, key: str) -> Any:
        if key not in self._data:
            raise self.fail(key, "missing")
        self._read.add(key)
        return self._data[key]

    def text(self, key: str) -> str:
        """A non-empty string."""
        value = self._take(key)
        if not isinstance(value, str) or not value.strip():
            raise self.fail(key, f"expected a non-empty string, got {value!r}")
        return value

    def choice(self, key: str, options: Sequence[str]) -> str:
        """A string that is one of the options."""
        value = self.text(key)
        if value not in options:
            raise self.fail(key, f"expected one of {', '.join(options)}, got {value!r}")
        return value

    def boolean(self, key: str) -> bool:
        """A true or false."""
        value = self._take(key)
        if not isinstance(value, bool):
            raise self.fail(key, f"expected true or false, got {value!r}")
        return value

    def integer(self, key: str, minimum: int) -> int:
        """A whole number of at least `minimum`."""
        value = self._take(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise self.fail(key, f"expected a whole number of at least {minimum}, got {value!r}")
        return value

    def number(self, key: str) -> Decimal:
        """A finite number, read exactly as written (a float by its text, not its bits)."""
        value = self._take(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise self.fail(key, f"expected a number, got {value!r}")
        number = Decimal(str(value))
        if not number.is_finite():
            raise self.fail(key, f"expected a finite number, got {value!r}")
        return number

    def duration(self, key: str) -> timedelta:
        """A duration written as text, such as `"5m"` or `"1h30m"`."""
        value = self._take(key)
        if not isinstance(value, str):
            raise self.fail(key, f'expected a duration string like "5m", got {value!r}')
        try:
            return parse_duration(value)
        except ValueError as error:
            raise self.fail(key, str(error)) from error

    def instant(self, key: str) -> datetime:
        """An instant written as UTC text, such as `"2026-12-03T21:15:00Z"`."""
        value = self._take(key)
        if not isinstance(value, str):
            raise self.fail(key, f'expected an instant like "2026-12-03T21:15:00Z", got {value!r}')
        try:
            return parse_instant(value)
        except ValueError as error:
            raise self.fail(key, str(error)) from error

    def strings(self, key: str) -> tuple[str, ...]:
        """A non-empty list of strings."""
        value = self._take(key)
        if not isinstance(value, list) or not value or not all(isinstance(s, str) for s in value):
            raise self.fail(key, f"expected a non-empty list of strings, got {value!r}")
        return tuple(value)

    def table(self, key: str) -> Table:
        """A nested table."""
        value = self._take(key)
        if not isinstance(value, dict):
            raise self.fail(key, f"expected a table, got {value!r}")
        dotted = f"{self._path}.{key}" if self._path else key
        return Table(value, self._source, dotted)

    def tables(self, key: str) -> list[Table]:
        """A non-empty list of tables, each named by its dotted key and position."""
        value = self._take(key)
        if not isinstance(value, list) or not value or not all(isinstance(t, dict) for t in value):
            raise self.fail(key, f"expected a non-empty list of tables, got {value!r}")
        dotted = f"{self._path}.{key}" if self._path else key
        return [Table(item, self._source, f"{dotted}[{i}]") for i, item in enumerate(value)]

    def rest(self) -> dict[str, Any]:
        """Every key nobody has read yet, with its value; they then count as read."""
        unread = {key: value for key, value in self._data.items() if key not in self._read}
        self._read.update(unread)
        return unread

    def done(self) -> None:
        """Raises if the table holds a key nobody read."""
        unknown = sorted(set(self._data) - self._read)
        if unknown:
            raise self.fail(unknown[0], "unknown key")
