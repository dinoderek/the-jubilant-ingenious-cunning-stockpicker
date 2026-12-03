"""The ledger: events appended to the data directory's `events/` files, and queries over them.

The files are the truth. Each query and write first checks the SQLite index
(`stockpicker.core.index`) against the files, rebuilds it if they differ, and
then reads it. The ledger keeps one table there, derived from `records`:

    ledger_events(run, tick, step, kind, at_us, partition, line)   primary key (run, tick, step)

`at_us` is the event's `at` in microseconds since the Unix epoch, and
`(partition, line)` is its row in `records`. A write appends the event's line
and adds both rows in one transaction, so the index stays current without a
rebuild; a crash between the two leaves the index stale, and the next call
rebuilds it.

Rules every write and rebuild enforces:

- **Idempotent.** An event whose run, tick and step are already recorded is
  not written again; a different event under that key is a `LedgerConflictError`.
- **A run begins with its start.** Its first event is its `run` event, and it
  has no other.
- **Time runs one way.** Every event of a tick shares its `at`, and a later
  tick never has an earlier `at`.

A write also refuses a run, snapshot or fill payload that replay could not add
up (`check_payload`); a rebuild checks only the rules above.

Every call holds an exclusive lock on `.ledger.lock` in the data directory, so
concurrent processes write one at a time. Readers of other kinds may rebuild the
index without that lock, so each call also checks, on its own connection, that
the index holds the events files as they are, and rebuilds it if not.
"""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import current_index, holds_current, index_record, rebuild_index
from stockpicker.core.records import append_jsonl, encode_json
from stockpicker.core.timeutil import format_instant, require_utc
from stockpicker.ledger.events import FILL, RUN, Event, LedgerError, check_payload, read_money

LOCK_FILE = ".ledger.lock"
_ATTEMPTS = 5
EVENTS = "events"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TABLE = """
CREATE TABLE ledger_events (
    run TEXT NOT NULL,
    tick INTEGER NOT NULL,
    step TEXT NOT NULL,
    kind TEXT NOT NULL,
    at_us INTEGER NOT NULL,
    partition INTEGER NOT NULL,
    line INTEGER NOT NULL,
    PRIMARY KEY (run, tick, step)
) WITHOUT ROWID
"""
_SELECT = """
SELECT r.body FROM ledger_events e
JOIN records r ON r.kind = 'events' AND r.partition = e.partition AND r.line = e.line
"""
# Ticks of one run whose `at` is earlier than an earlier tick's, or not shared by all
# of the tick's events.
_DISORDER = """
SELECT run, tick FROM (
    SELECT run, tick, lo, hi, max(hi) OVER (
        PARTITION BY run ORDER BY tick ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
    ) AS before
    FROM (SELECT run, tick, min(at_us) AS lo, max(at_us) AS hi FROM ledger_events
          GROUP BY run, tick)
) WHERE lo <> hi OR lo < before ORDER BY run, tick LIMIT 1
"""


class LedgerConflictError(LedgerError):
    """A different event is already recorded under the same run, tick and step."""


class Ledger:
    """The ledger in one data directory."""

    def __init__(self, data: DataDir):
        self._data = data

    def record(self, event: Event) -> bool:
        """Appends the event; returns False if that exact event was already recorded.

        Raises LedgerConflictError if a different event holds its run, tick and step, and
        LedgerError if it would break the ledger's other rules.
        """
        record = event.to_record()
        with self._index() as connection:
            stored = _stored_body(connection, event)
            if stored is not None:
                if stored == encode_json(record):
                    return False
                raise LedgerConflictError(
                    f"run {event.run} tick {event.tick} step {event.step} already holds "
                    f"a different event: {stored}"
                )
            _check_place(connection, event)
            check_payload(event, _currency(connection, event.run) if event.kind == FILL else None)
            partition = _partition(event)
            append_jsonl(self._data.partition_file(EVENTS, partition), record)
            line = index_record(connection, self._data, EVENTS, partition, record)
            _insert(connection, event, partition, line)
            connection.commit()
        return True

    def runs(self) -> list[str]:
        """Every run with an event, in order."""
        with self._index() as connection:
            rows = connection.execute("SELECT DISTINCT run FROM ledger_events ORDER BY run")
            return [run for (run,) in rows]

    def events(
        self, run: str, *, tick: int | None = None, until: datetime | None = None
    ) -> list[Event]:
        """A run's events in order (by tick, then as recorded).

        `tick` keeps one tick's events; `until` keeps events whose `at` is at or before it.
        """
        query = _SELECT + " WHERE e.run = ?"
        parameters: list[Any] = [run]
        if tick is not None:
            query += " AND e.tick = ?"
            parameters.append(tick)
        if until is not None:
            query += " AND e.at_us <= ?"
            parameters.append(_micros(require_utc(until, "until")))
        query += " ORDER BY e.tick, e.partition, e.line"
        with self._index() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [_decode(body) for (body,) in rows]

    def rebuild(self) -> None:
        """Rebuilds the index from the files, whether or not it was current."""
        with _locked(self._data.root):
            rebuild_index(self._data)
            connection = _connect(self._data.index_path)
            try:
                _ensure_table(connection)
            finally:
                connection.close()

    @contextmanager
    def _index(self) -> Iterator[sqlite3.Connection]:
        """A connection to an index that holds the events files as they are, under the lock."""
        with _locked(self._data.root):
            connection = self._connect_current()
            try:
                _ensure_table(connection)
                yield connection
            finally:
                connection.close()

    def _connect_current(self) -> sqlite3.Connection:
        """Connects, then checks the events this connection sees against the files.

        The lock keeps the events files still, but another kind's reader may rebuild
        and replace the index without it, so a check by path is not enough: an index it
        swaps in may predate a recorded event. Such a connection is rebuilt and retried.
        """
        for _ in range(_ATTEMPTS):
            connection = _connect(current_index(self._data))
            if holds_current(connection, self._data, EVENTS):
                return connection
            connection.close()
            rebuild_index(self._data)
        raise LedgerError(f"the index kept changing under the ledger in {_ATTEMPTS} attempts")


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with (root / LOCK_FILE).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, autocommit=False)


def _ensure_table(connection: sqlite3.Connection) -> None:
    """Adds the ledger's table to an index that lacks it, checking every event."""
    found = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ledger_events'"
    ).fetchone()
    if found is not None:
        return
    connection.execute(_TABLE)
    rows = connection.execute(
        "SELECT partition, line, body FROM records WHERE kind = ? ORDER BY partition, line",
        (EVENTS,),
    ).fetchall()
    started: set[str] = set()
    for partition, line, body in rows:
        try:
            event = _decode(body)
            _check_start(event, started)
            _insert(connection, event, partition, line)
        except LedgerError as error:
            connection.rollback()
            raise LedgerError(f"events partition {partition}, line {line}: {error}") from error
    disorder = connection.execute(_DISORDER).fetchone()
    if disorder is not None:
        connection.rollback()
        run, tick = disorder
        raise LedgerError(f"run {run} tick {tick}: its time is out of order with the run's")
    connection.commit()


def _check_start(event: Event, started: set[str]) -> None:
    """Refuses a run whose first event is not its run event, or that has a second one."""
    is_start = (event.tick, event.step, event.kind) == (0, RUN, RUN)
    if event.run not in started and not is_start:
        raise LedgerError(f"run {event.run}'s first event is not its {RUN} event")
    if event.run in started and event.kind == RUN:
        raise LedgerError(f"run {event.run} has a second {RUN} event")
    started.add(event.run)


def _insert(connection: sqlite3.Connection, event: Event, partition: int, line: int) -> None:
    try:
        connection.execute(
            "INSERT INTO ledger_events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event.run, event.tick, event.step, event.kind, _micros(event.at), partition, line),
        )
    except sqlite3.IntegrityError as error:
        raise LedgerError(
            f"run {event.run} tick {event.tick} step {event.step} is recorded twice"
        ) from error


def _stored_body(connection: sqlite3.Connection, event: Event) -> str | None:
    row = connection.execute(
        _SELECT + " WHERE e.run = ? AND e.tick = ? AND e.step = ?", event.key
    ).fetchone()
    return None if row is None else str(row[0])


def _check_place(connection: sqlite3.Connection, event: Event) -> None:
    """Refuses an event that would break the run's start or its order in time."""
    at = _micros(event.at)
    started = connection.execute(
        "SELECT 1 FROM ledger_events WHERE run = ? AND tick = 0 AND step = ? AND kind = ?",
        (event.run, RUN, RUN),
    ).fetchone()
    is_start = (event.tick, event.step, event.kind) == (0, RUN, RUN)
    if started is None and not is_start:
        raise LedgerError(f"run {event.run} has no {RUN} event; record it first")
    if started is not None and event.kind == RUN:
        raise LedgerError(f"run {event.run} already has its {RUN} event")
    before, same, after = connection.execute(
        "SELECT max(CASE WHEN tick < ?1 THEN at_us END), "
        "max(CASE WHEN tick = ?1 THEN at_us END), "
        "min(CASE WHEN tick > ?1 THEN at_us END) FROM ledger_events WHERE run = ?2",
        (event.tick, event.run),
    ).fetchone()
    when = format_instant(event.at)
    if same is not None and same != at:
        raise LedgerError(f"run {event.run} tick {event.tick} is at another time than {when}")
    if (before is not None and at < before) or (after is not None and at > after):
        raise LedgerError(f"run {event.run} tick {event.tick} at {when} is out of order")


def _currency(connection: sqlite3.Connection, run: str) -> str:
    """The run's currency, from its run event's starting cash."""
    start = _decode(
        str(
            connection.execute(
                _SELECT + " WHERE e.run = ? AND e.tick = 0 AND e.step = ?", (run, RUN)
            ).fetchone()[0]
        )
    )
    return read_money(start.data, "starting_cash").currency


def _partition(event: Event) -> int:
    try:
        return partition_index(event.at)
    except ValueError as error:
        raise LedgerError(str(error)) from error


def _micros(instant: datetime) -> int:
    return (instant - _EPOCH) // timedelta(microseconds=1)


def _decode(body: str) -> Event:
    return Event.from_record(json.loads(body))
