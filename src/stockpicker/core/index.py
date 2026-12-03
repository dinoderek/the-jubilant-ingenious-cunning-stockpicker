"""The SQLite index, rebuilt from the data directory's files.

The files are the source of truth, so the index is disposable: `rebuild_index`
reads every partition file in a fixed order and writes a fresh database, so
rebuilding twice gives the same rows. Two tables:

    records(kind, partition, line, body)   primary key (kind, partition, line)
    sources(kind, partition, size)         primary key (kind, partition)

`body` is the record as canonical JSON (a CSV row becomes an object keyed by its
header); `line` is its 1-based position among the file's records. `sources`
holds each file's size in bytes when it was read: the files are append-only, so
`index_is_current` compares those sizes with the files to tell whether the index
still matches them. Every writer should keep the index current with
`index_record` after each append: an append it misses makes the next reader
rebuild the whole index. Later layers add their own tables,
derived from `records`, to the same database.
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from stockpicker.core.datadir import KINDS, PARTITION_DIGITS, DataDir
from stockpicker.core.records import RecordError, encode_json, read_csv, read_jsonl

_SCHEMA = (
    """
CREATE TABLE records (
    kind TEXT NOT NULL,
    partition INTEGER NOT NULL,
    line INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (kind, partition, line)
) WITHOUT ROWID
""",
    """
CREATE TABLE sources (
    kind TEXT NOT NULL,
    partition INTEGER NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (kind, partition)
) WITHOUT ROWID
""",
)
_PARTITION_FILE = re.compile(rf"(\d{{{PARTITION_DIGITS}}})\.(jsonl|csv)")


def rebuild_index(data: DataDir) -> Path:
    """Replaces `index.sqlite` with one built from the partition files; returns its path.

    The new index is built in a uniquely named scratch file and moved into place, so a
    failed or concurrent rebuild never leaves a partial index. Each file's size is taken
    before it is read: a record appended meanwhile makes the index look stale, never current.
    """
    data.root.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".index-", suffix=".sqlite", dir=data.root)
    os.close(handle)
    scratch = Path(name)
    connection = sqlite3.connect(scratch)
    try:
        for statement in _SCHEMA:
            connection.execute(statement)
        for kind, partition, path in _all_files(data):
            size = path.stat().st_size
            connection.execute("INSERT INTO sources VALUES (?, ?, ?)", (kind, partition, size))
            connection.executemany(
                "INSERT INTO records VALUES (?, ?, ?, ?)",
                (
                    (kind, partition, line, encode_json(record))
                    for line, record in enumerate(_read(path, KINDS[kind]), start=1)
                ),
            )
        connection.commit()
    except BaseException:
        connection.close()
        scratch.unlink(missing_ok=True)
        raise
    connection.close()
    scratch.replace(data.index_path)
    return data.index_path


def index_is_current(connection: sqlite3.Connection, data: DataDir) -> bool:
    """True if the index on `connection` was built from the files as they are now.

    An index with no `sources` table, from before it existed, or a file that is not an
    SQLite database at all, is not current.
    """
    try:
        recorded = connection.execute("SELECT kind, partition, size FROM sources").fetchall()
    except sqlite3.DatabaseError:
        return False
    actual = {(kind, partition): path.stat().st_size for kind, partition, path in _all_files(data)}
    return {(kind, partition): size for kind, partition, size in recorded} == actual


def index_record(
    connection: sqlite3.Connection,
    data: DataDir,
    kind: str,
    partition: int,
    record: Mapping[str, Any],
) -> int:
    """Adds a record just appended to a partition file; returns its line number.

    `record` must be what reading the file back yields (for CSV, a row of strings), so the
    row equals a rebuild's. Call it right after the append, inside the caller's transaction
    (it does not commit), with no other writer appending to that file meanwhile, on an
    index that was current before the append. The file's new size is recorded, so the
    index stays current.
    """
    path = data.partition_file(kind, partition)
    (count,) = connection.execute(
        "SELECT count(*) FROM records WHERE kind = ? AND partition = ?", (kind, partition)
    ).fetchone()
    line = int(count) + 1
    connection.execute(
        "INSERT INTO records VALUES (?, ?, ?, ?)", (kind, partition, line, encode_json(record))
    )
    connection.execute(
        "INSERT OR REPLACE INTO sources VALUES (?, ?, ?)", (kind, partition, path.stat().st_size)
    )
    return line


def _all_files(data: DataDir) -> Iterator[tuple[str, int, Path]]:
    for kind in KINDS:
        for partition, path in _partition_files(data.root / kind, KINDS[kind]):
            yield kind, partition, path


def _partition_files(directory: Path, suffix: str) -> list[tuple[int, Path]]:
    if not directory.is_dir():
        return []
    found: list[tuple[int, Path]] = []
    for path in directory.iterdir():
        if path.name.startswith("."):
            continue
        match = _PARTITION_FILE.fullmatch(path.name)
        if match is None or match.group(2) != suffix:
            raise RecordError(f"{path}: not a partition file of {directory.name}")
        found.append((int(match.group(1)), path))
    return sorted(found)


def _read(path: Path, suffix: str) -> Iterator[dict[str, Any]]:
    return read_jsonl(path) if suffix == "jsonl" else read_csv(path)
