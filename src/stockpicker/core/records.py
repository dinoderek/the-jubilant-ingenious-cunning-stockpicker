"""Append-only record files: JSON Lines and CSV.

Appending never rewrites existing bytes. JSON is written canonically (sorted
keys, no extra spaces, no NaN or infinity), so the same record is always the
same line. Each append is one write, flushed to disk, but a crash mid-write can
leave a partial last line: reading, and appending, then raise `RecordError`
naming the file, which must be repaired by hand.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any


class RecordError(Exception):
    """A record file that cannot be read back."""


def encode_json(record: Mapping[str, Any]) -> str:
    """The canonical one-line JSON text of a record; raises for values JSON cannot hold."""
    return json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    """Appends one record as a line, creating the file and its directory if needed."""
    line = encode_json(record) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if _torn(path):
        raise RecordError(f"{path}: the last line is incomplete; repair it before appending")
    with path.open("ab") as handle:
        handle.write(line.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Yields each record of a JSON Lines file; a bad line raises RecordError with its place."""
    with path.open("rb") as handle:
        for number, raw in enumerate(handle, start=1):
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError as error:
                raise RecordError(f"{path}:{number}: not UTF-8 text") from error
            try:
                record = json.loads(line, parse_constant=_reject_constant)
            except json.JSONDecodeError as error:
                raise RecordError(f"{path}:{number}: not valid JSON: {error.msg}") from error
            except ValueError as error:
                raise RecordError(f"{path}:{number}: {error}") from error
            if not isinstance(record, dict):
                raise RecordError(f"{path}:{number}: expected a JSON object")
            yield record


def _torn(path: Path) -> bool:
    """True if the file exists, is not empty, and does not end in a newline."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    with path.open("rb") as handle:
        handle.seek(-1, os.SEEK_END)
        return handle.read(1) != b"\n"


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not valid JSON")


def append_csv(path: Path, columns: Sequence[str], row: Mapping[str, str]) -> None:
    """Appends one row, writing the header first if the file is new.

    An existing file's header must equal `columns`, and the row must have exactly those keys.
    """
    append_csv_rows(path, columns, [row])


def append_csv_rows(path: Path, columns: Sequence[str], rows: Sequence[Mapping[str, str]]) -> None:
    """Appends rows in one write, as `append_csv` does each; no rows writes nothing."""
    if len(set(columns)) != len(columns):
        raise ValueError(f"columns must be distinct, got {list(columns)}")
    for row in rows:
        if set(row) != set(columns):
            raise ValueError(f"row keys {sorted(row)} do not match columns {sorted(columns)}")
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if _torn(path):
        raise RecordError(f"{path}: the last line is incomplete; repair it before appending")
    fresh = not path.exists() or path.stat().st_size == 0
    if not fresh and _header(path) != list(columns):
        raise RecordError(f"{path}: header does not match the columns {list(columns)}")
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=list(columns), lineterminator="\n")
    if fresh:
        writer.writeheader()
    writer.writerows(rows)
    with path.open("ab") as handle:
        handle.write(text.getvalue().encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def read_csv(path: Path) -> Iterator[dict[str, str]]:
    """Yields each CSV row as a dict keyed by its header.

    A ragged row, or a last line with no newline (a torn write, whose values may be cut
    short), raises RecordError.
    """
    if _torn(path):
        raise RecordError(f"{path}: the last line is incomplete; repair it before reading")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise RecordError(f"{path}: not UTF-8 text at byte {error.start}") from error
    reader = csv.DictReader(io.StringIO(text, newline=""))
    for row in reader:
        if None in row or None in row.values():
            raise RecordError(f"{path}:{reader.line_num}: row does not match the header")
        yield dict(row)


def _header(path: Path) -> list[str]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return next(csv.reader(handle), [])
