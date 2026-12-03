"""Session transcripts: one JSON line per model session, in the data directory's
`sessions/` partition files.

A transcript is too big for a ledger event, so the ledger's `session` event
holds a pointer to it instead: `sessions/<partition file>:<line>`. A record is
appended to the partition of the instant it is filed under (its tick's as-of),
and added to the SQLite index in the same step, so the index stays current.
Lines are only ever appended, so a pointer never moves.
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


class TranscriptError(Exception):
    """A pointer that names no transcript."""


def record_transcript(data: DataDir, at: datetime, record: Mapping[str, Any]) -> str:
    """Appends one session's record, filed under `at`; returns its pointer."""
    partition = partition_index(at)
    path = data.partition_file(SESSIONS, partition)
    with index_lock(data):
        connection = sqlite3.connect(current_index(data, held=True), autocommit=False)
        try:
            append_jsonl(path, record)
            line = index_record(connection, data, SESSIONS, partition, record)
            connection.commit()
        finally:
            connection.close()
    return f"{SESSIONS}/{path.name}:{line}"


def read_transcript(data: DataDir, pointer: str) -> dict[str, Any]:
    """The record a pointer names."""
    where, _, number = pointer.rpartition(":")
    path = (data.root / where).resolve()
    inside = path.parent == (data.root / SESSIONS).resolve()
    if not inside or not number.isdecimal() or not path.is_file():
        raise TranscriptError(f"no transcript at {pointer!r}")
    for line, record in enumerate(read_jsonl(path), start=1):
        if line == int(number):
            return record
    raise TranscriptError(f"no transcript at {pointer!r}")
