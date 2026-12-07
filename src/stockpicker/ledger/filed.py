"""Filed records: session transcripts in `sessions/`, resolved universes in
`universes/`, price sets in `prices/`, fill prices in `fills/`, earnings dates in
`earnings/`, models' claimed cutoffs in `claims/`
(`stockpicker.pickers.cutoff`), research outputs in `research/`
(`stockpicker.research.outputs`), research sets in `researchsets/`
(`stockpicker.research.researchset`), and packages in `packages/`
(`stockpicker.collector.package`).

A record too big for a ledger event, or shared by many runs, is filed, and an
event holds a pointer to it instead: `<kind>/<partition file>:<line>`. A record
is appended to the partition of the instant it is filed under (a transcript's
tick as-of, a universe's, price set's, fill prices' or research
output's, research set's or package's instant, an earnings record's fetch), and added to the
SQLite index in the same step, so the index stays current. Lines are only ever
appended, so a pointer never moves.

A record keyed by its inputs is filed once (`file_once`): a stage looks it up
by those inputs in the partition of its instant, and files it only if absent.
`find_where` finds records of a kind by a top-level field across every partition,
through the index, and `every_filed` lists them all.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import current_index, index_lock, index_record
from stockpicker.core.records import append_jsonl, read_jsonl

SESSIONS = "sessions"
UNIVERSES = "universes"
PRICES = "prices"
FILLS = "fills"
EARNINGS = "earnings"
RESEARCH = "research"
RESEARCH_SETS = "researchsets"
PACKAGES = "packages"

Match = Callable[[Mapping[str, Any]], bool]
"""Tells whether a filed record is the one a lookup wants."""


class FiledError(Exception):
    """A pointer that names no filed record."""


@dataclass(frozen=True)
class FiledRecord:
    """A filed record and its pointer."""

    pointer: str
    record: Mapping[str, Any]


def file_record(data: DataDir, kind: str, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends one record of a JSON Lines kind, filed under `at`; returns its pointer."""
    with index_lock(data):
        return _append(data, kind, at, record)


def find_filed(data: DataDir, kind: str, at: datetime, match: Match) -> FiledRecord | None:
    """The first record of `kind` filed under `at`'s partition that `match` accepts."""
    path = data.partition_path(kind, at)
    if not path.is_file():
        return None
    for line, record in enumerate(read_jsonl(path), start=1):
        if match(record):
            return FiledRecord(f"{kind}/{path.name}:{line}", record)
    return None


def find_all(data: DataDir, kind: str, at: datetime, match: Match) -> list[FiledRecord]:
    """Every record of `kind` filed under `at`'s partition that `match` accepts, in filing
    order."""
    path = data.partition_path(kind, at)
    if not path.is_file():
        return []
    return [
        FiledRecord(f"{kind}/{path.name}:{line}", record)
        for line, record in enumerate(read_jsonl(path), start=1)
        if match(record)
    ]


def find_where(data: DataDir, kind: str, field: str, value: str) -> list[FiledRecord]:
    """Every record of `kind`, in any partition, whose top-level `field` is `value`, in
    filing order: by partition, then line."""
    if not field.isidentifier():
        raise ValueError(f"a field name is an identifier, got {field!r}")
    return _indexed(data, kind, "AND json_extract(body, ?) = ?", (f"$.{field}", value))


def every_filed(data: DataDir, kind: str) -> list[FiledRecord]:
    """Every record of `kind`, in any partition, in filing order."""
    return _indexed(data, kind, "", ())


def _indexed(data: DataDir, kind: str, where: str, values: tuple[str, ...]) -> list[FiledRecord]:
    """The index's records of `kind` that `where` keeps, by partition, then line."""
    connection = sqlite3.connect(current_index(data))
    try:
        rows = connection.execute(
            "SELECT partition, line, body FROM records"
            f" WHERE kind = ? {where} ORDER BY partition, line",
            (kind, *values),
        ).fetchall()
    finally:
        connection.close()
    return [
        FiledRecord(f"{kind}/{data.partition_file(kind, partition).name}:{line}", json.loads(body))
        for partition, line, body in rows
    ]


def file_once(
    data: DataDir, kind: str, at: datetime, record: Mapping[str, Any], match: Match
) -> FiledRecord:
    """The record `match` finds filed under `at`; if there is none, files `record` first.

    The lookup and the append happen under `index_lock`, so two writers never file the
    same record twice. A record already there is returned as it was filed, and nothing
    is written.
    """
    with index_lock(data):
        found = find_filed(data, kind, at, match)
        if found is not None:
            return found
        return FiledRecord(_append(data, kind, at, record), dict(record))


def _append(data: DataDir, kind: str, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends and indexes one record; the caller holds `index_lock`."""
    partition = partition_index(at)
    path = data.partition_file(kind, partition)
    connection = sqlite3.connect(current_index(data, held=True), autocommit=False)
    try:
        append_jsonl(path, record)
        line = index_record(connection, data, kind, partition, record)
        connection.commit()
    finally:
        connection.close()
    return f"{kind}/{path.name}:{line}"


def read_filed(data: DataDir, kind: str, pointer: str) -> dict[str, Any]:
    """The record of `kind` a pointer names."""
    where, _, number = pointer.rpartition(":")
    path = (data.root / where).resolve()
    inside = path.parent == (data.root / kind).resolve()
    if not inside or not number.isdecimal() or not path.is_file():
        raise FiledError(f"no {kind} record at {pointer!r}")
    for line, record in enumerate(read_jsonl(path), start=1):
        if line == int(number):
            return record
    raise FiledError(f"no {kind} record at {pointer!r}")


def record_transcript(data: DataDir, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends one session's record, filed under `at`; returns its pointer."""
    return file_record(data, SESSIONS, at, record)


def read_transcript(data: DataDir, pointer: str) -> dict[str, Any]:
    """The transcript a pointer names."""
    return read_filed(data, SESSIONS, pointer)
