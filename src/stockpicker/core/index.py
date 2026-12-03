"""The SQLite index, rebuilt from the data directory's files.

The files are the source of truth, so the index is disposable: `rebuild_index`
reads every partition file in a fixed order and writes a fresh database, so
rebuilding twice gives the same rows. One table holds every record:

    records(kind, partition, line, body)   primary key (kind, partition, line)

`body` is the record as canonical JSON (a CSV row becomes an object keyed by its
header). Later layers build their own tables from it: per connection, or kept in
the index file and rebuilt when a rebuild has dropped them. Either way a rebuild
never leaves them stale.

    sources(kind, partition, size)         primary key (kind, partition)

records each file's size as read. Files only grow, so `current_index` can tell a
stale index from the file sizes alone and rebuild it. A writer that adds each
record it appends with `index_record` keeps the index current, so the next
reader need not rebuild it. Rebuilds and every write to the index hold
`index_lock`; reads need not.
"""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from stockpicker.core.datadir import KINDS, PARTITION_DIGITS, DataDir
from stockpicker.core.records import RecordError, encode_json, read_csv, read_jsonl

_SCHEMA = """
CREATE TABLE records (
    kind TEXT NOT NULL,
    partition INTEGER NOT NULL,
    line INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (kind, partition, line)
) WITHOUT ROWID;
CREATE TABLE sources (
    kind TEXT NOT NULL,
    partition INTEGER NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (kind, partition)
) WITHOUT ROWID;
"""
INDEX_LOCK = ".index.lock"
_PARTITION_FILE = re.compile(rf"(\d{{{PARTITION_DIGITS}}})\.(jsonl|csv)")


@contextmanager
def index_lock(data: DataDir) -> Iterator[None]:
    """Holds the data directory's exclusive index lock, blocking until it is free.

    A rebuild replaces `index.sqlite` under this lock, and anything that writes to the
    index holds it for its whole transaction: SQLite ties a write's rollback journal to
    the file's path, so a file replaced mid-write could take on the old file's journal.
    Locks belong to an open file, so a caller holding it passes `held=True` instead of
    taking it again.
    """
    data.root.mkdir(parents=True, exist_ok=True)
    with (data.root / INDEX_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def rebuild_index(data: DataDir, *, held: bool = False) -> Path:
    """Replaces `index.sqlite` with one built from the partition files; returns its path.

    The new index is built in a uniquely named scratch file and moved into place, so a
    failed or concurrent rebuild never leaves a partial index. It holds `index_lock`,
    unless `held` says the caller already does.
    """
    if not held:
        with index_lock(data):
            return rebuild_index(data, held=True)
    data.root.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".index-", suffix=".sqlite", dir=data.root)
    os.close(handle)
    scratch = Path(name)
    connection = sqlite3.connect(scratch)
    try:
        connection.executescript(_SCHEMA)
        sources: list[tuple[str, int, int]] = []
        connection.executemany("INSERT INTO records VALUES (?, ?, ?, ?)", _rows(data, sources))
        connection.executemany("INSERT INTO sources VALUES (?, ?, ?)", sources)
        connection.commit()
    except BaseException:
        connection.close()
        scratch.unlink(missing_ok=True)
        raise
    connection.close()
    scratch.replace(data.index_path)
    return data.index_path


def current_index(data: DataDir, *, held: bool = False) -> Path:
    """The index, rebuilt first if it is missing or any partition file changed size.

    `held` says the caller already holds `index_lock`.
    """
    if not _is_current(data):
        rebuild_index(data, held=held)
    return data.index_path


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
    (it does not commit) and under `index_lock`, with no other writer appending to that
    file meanwhile, on an index that was current before the append. The file's new size
    is recorded, so the index stays current.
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


def _is_current(data: DataDir) -> bool:
    if not data.index_path.is_file():
        return False
    connection = sqlite3.connect(f"{data.index_path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        indexed = set(connection.execute("SELECT kind, partition, size FROM sources"))
    except sqlite3.DatabaseError:
        return False
    finally:
        connection.close()
    return indexed == set(_sizes(data))


def _sizes(data: DataDir) -> Iterator[tuple[str, int, int]]:
    for kind in KINDS:
        for partition, path in _partition_files(data.root / kind, KINDS[kind]):
            yield kind, partition, path.stat().st_size


def _rows(
    data: DataDir, sources: list[tuple[str, int, int]]
) -> Iterator[tuple[str, int, int, str]]:
    """Every record; appends each file's size, taken before it is read, to `sources`.

    A file that grows while it is read is recorded at its smaller size, so the next
    `current_index` sees the growth and rebuilds.
    """
    for kind in KINDS:
        for partition, path in _partition_files(data.root / kind, KINDS[kind]):
            sources.append((kind, partition, path.stat().st_size))
            for line, record in enumerate(_read(path, KINDS[kind]), start=1):
                yield kind, partition, line, encode_json(record)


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
