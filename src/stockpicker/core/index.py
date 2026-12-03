"""The SQLite index, rebuilt from the data directory's files.

The files are the source of truth, so the index is disposable: `rebuild_index`
reads every partition file in a fixed order and writes a fresh database, so
rebuilding twice gives the same rows. One table holds every record:

    records(kind, partition, line, body)   primary key (kind, partition, line)

`body` is the record as canonical JSON (a CSV row becomes an object keyed by its
header). Later layers add their own views or tables over it.
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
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
) WITHOUT ROWID
"""
_PARTITION_FILE = re.compile(rf"(\d{{{PARTITION_DIGITS}}})\.(jsonl|csv)")


def rebuild_index(data: DataDir) -> Path:
    """Replaces `index.sqlite` with one built from the partition files; returns its path.

    The new index is built in a uniquely named scratch file and moved into place, so a
    failed or concurrent rebuild never leaves a partial index.
    """
    data.root.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".index-", suffix=".sqlite", dir=data.root)
    os.close(handle)
    scratch = Path(name)
    connection = sqlite3.connect(scratch)
    try:
        connection.execute(_SCHEMA)
        connection.executemany("INSERT INTO records VALUES (?, ?, ?, ?)", _rows(data))
        connection.commit()
    except BaseException:
        connection.close()
        scratch.unlink(missing_ok=True)
        raise
    connection.close()
    scratch.replace(data.index_path)
    return data.index_path


def _rows(data: DataDir) -> Iterator[tuple[str, int, int, str]]:
    for kind in KINDS:
        for partition, path in _partition_files(data.root / kind, KINDS[kind]):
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
