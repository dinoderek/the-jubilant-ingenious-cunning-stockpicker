"""Filed records: session transcripts in `sessions/`, dossiers in `dossiers/`.

A transcript or a dossier is too big for a ledger event, so an event holds a
pointer to it instead: `<kind>/<partition file>:<line>`. A record is appended
to the partition of the instant it is filed under (a transcript's tick as-of,
a dossier's creation), and added to the SQLite index in the same step, so the
index stays current. Lines are only ever appended, so a pointer never moves.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import current_index, index_lock, index_record
from stockpicker.core.records import append_jsonl, read_jsonl

SESSIONS = "sessions"
DOSSIERS = "dossiers"


class TranscriptError(Exception):
    """A pointer that names no filed record."""


def file_record(data: DataDir, kind: str, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends one record of a JSON Lines kind, filed under `at`; returns its pointer."""
    partition = partition_index(at)
    path = data.partition_file(kind, partition)
    with index_lock(data):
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
        raise TranscriptError(f"no {kind} record at {pointer!r}")
    for line, record in enumerate(read_jsonl(path), start=1):
        if line == int(number):
            return record
    raise TranscriptError(f"no {kind} record at {pointer!r}")


def record_transcript(data: DataDir, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends one session's record, filed under `at`; returns its pointer."""
    return file_record(data, SESSIONS, at, record)


def read_transcript(data: DataDir, pointer: str) -> dict[str, Any]:
    """The transcript a pointer names."""
    return read_filed(data, SESSIONS, pointer)
