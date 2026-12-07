"""The data directory: where append-only data lives, outside the repo.

`$STOCKPICKER_DATA` names it; the default is `~/stockpicker-data`. Each kind of
data has a subdirectory of partition files, named by an integer partition
index: the number of whole `PARTITION_SPAN`s between the Unix epoch and the
record's instant. A partition is a stretch of time, never a calendar date, so
it works for any cadence. The files are the source of truth; `index.sqlite` is
rebuilt from them (`stockpicker.core.index`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from stockpicker.core.timeutil import require_utc

ENV_VAR = "STOCKPICKER_DATA"
DEFAULT_DIRNAME = "stockpicker-data"
INDEX_FILE = "index.sqlite"
PARTITION_SPAN = timedelta(hours=168)
KINDS: Mapping[str, str] = {
    "events": "jsonl",
    "bars": "csv",
    "actions": "csv",
    "captures": "jsonl",
    "dossiers": "jsonl",
    "sessions": "jsonl",
    "universes": "jsonl",
    "prices": "jsonl",
    "fills": "jsonl",
    "earnings": "jsonl",
    "claims": "jsonl",
    "research": "jsonl",
    "researchsets": "jsonl",
    "packages": "jsonl",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
PARTITION_DIGITS = 8


def resolve_data_dir(environ: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    """`$STOCKPICKER_DATA` if set and non-empty, else `<home>/stockpicker-data`.

    The variable must name an absolute path (`~` allowed), so the data never lands
    wherever a command happens to run, such as inside the repo.
    """
    env = os.environ if environ is None else environ
    chosen = env.get(ENV_VAR, "").strip()
    if chosen:
        path = Path(chosen).expanduser()
        if not path.is_absolute():
            raise ValueError(f"${ENV_VAR} must be an absolute path, got {chosen!r}")
        return path
    return (home or Path.home()) / DEFAULT_DIRNAME


def partition_index(instant: datetime, span: timedelta = PARTITION_SPAN) -> int:
    """The index of the `span`-long stretch since the Unix epoch that holds the instant.

    Instants before the epoch have no partition.
    """
    if require_utc(instant) < _EPOCH:
        raise ValueError(f"no partition before the Unix epoch: {instant!r}")
    return (instant - _EPOCH) // span


@dataclass(frozen=True)
class DataDir:
    """A data directory's layout."""

    root: Path

    def ensure(self) -> DataDir:
        """Creates the directory and one subdirectory per kind; returns self."""
        for kind in KINDS:
            (self.root / kind).mkdir(parents=True, exist_ok=True)
        return self

    @property
    def index_path(self) -> Path:
        """Where the SQLite index lives."""
        return self.root / INDEX_FILE

    def partition_path(self, kind: str, instant: datetime) -> Path:
        """The file that holds a record of this kind at this instant."""
        return self.partition_file(kind, partition_index(instant))

    def partition_file(self, kind: str, index: int) -> Path:
        """The file for one partition index of a kind."""
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}")
        return self.root / kind / f"{index:0{PARTITION_DIGITS}d}.{KINDS[kind]}"
