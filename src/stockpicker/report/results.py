"""The results tables: one row per run and tick, and the entities its IDs name.

They live in the SQLite index (`stockpicker.core.index`), built from its `records`
table, so they come only from the files. `results_index` yields a connection to
an index whose tables match the files: they are dropped and rebuilt, in one
transaction under the index lock, when `results_meta` records another
`SCHEMA_VERSION` or other file sizes than the index holds now. Rebuilding gives the
same rows, in the same order. Nothing here calls a market-data source or a model.

    results(experiment, run, repeat, mode, tick, instant, universe_id, price_set_id,
            research_set_id, picker_id, model_id, currency, value,
            return_since_start, tokens, status)             primary key (run, tick)

One row per run and tick that was skipped or decided; a tick still waiting for its
decision has none yet, and tick 0, a run's start, none.

    mode               `live`, or `replay` for a replay run
    tick, instant      the tick's sequence and its as-of instant
    universe_id,       the IDs the tick's `package` event names; null for a skipped
    price_set_id,      tick, which was served no package
    research_set_id
    picker_id          the picker configuration's ID
    model_id           the exact model ID the tick's last session reported; null for
                       a picker that ran none
    currency, value    the run's value at the tick, marked at the package's last
                       closes before trading, as a decimal string; null while a
                       holding is unpriced, or for a skipped tick
    return_since_start (value - starting cash) / starting cash, a decimal string
                       to 10 places; null when value is
    tokens             every count of the tick's picker sessions: fresh input,
                       output, cache writes and cache reads, summed; research
                       tokens belong to `research_sets`
    status             `decided`: the picker decided, even to trade nothing;
                       `held`: no decision, because the tick was skipped, its
                       decision window had passed, the usage limit was reached or the
                       cutoff guard refused the model; `failed`: the picker's
                       sessions crashed, timed out or gave invalid orders

The entity tables list each ID the rows name, with its name and settings; the
settings are text, JSON for objects, symbols separated by spaces:

    universes(id, name, symbols, instants)             instants resolved to that ID
    price_sets(id, universe_id, instant, symbols, missing)
    research_sets(id, universe_id, instant, settings, withheld, gaps, rejected,
                  dropped, tokens)
    pickers(id, name, kind, baseline, settings, portfolio)

`rejected` counts the set's outputs rejected for losing more than half their items,
`gaps` all its outputs with nothing to serve, `dropped` its dropped items, and
`tokens` the sessions of the research outputs filed for its universe and instant.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import digest
from stockpicker.core.index import current_index, index_lock
from stockpicker.core.records import encode_json
from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.events import (
    LATE,
    ORDERS,
    PACKAGE,
    SESSION,
    TICK,
    VALUATION,
    Event,
    LedgerError,
    read_money,
)
from stockpicker.report.history import RunHistory, TokenUse

SCHEMA_VERSION = 1
DECIDED, HELD, FAILED = "decided", "held", "failed"
LIVE, REPLAY = "live", "replay"
_PLACES = Decimal("1e-10")
_HELD_SESSIONS = frozenset({"usage-limit", "refused"})
_DROP = "DROP TABLE IF EXISTS "
_TABLES = ("results", "universes", "price_sets", "research_sets", "pickers", "results_meta")
_SCHEMA = """
CREATE TABLE results_meta (schema_version INTEGER NOT NULL, sources TEXT NOT NULL);
CREATE TABLE results (
    experiment TEXT NOT NULL, run TEXT NOT NULL, repeat INTEGER NOT NULL,
    mode TEXT NOT NULL, tick INTEGER NOT NULL, instant TEXT NOT NULL,
    universe_id TEXT, price_set_id TEXT, research_set_id TEXT,
    picker_id TEXT NOT NULL, model_id TEXT, currency TEXT NOT NULL,
    value TEXT, return_since_start TEXT, tokens INTEGER NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (run, tick)
) WITHOUT ROWID;
CREATE TABLE universes (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, symbols TEXT NOT NULL, instants INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE price_sets (
    id TEXT PRIMARY KEY, universe_id TEXT NOT NULL, instant TEXT NOT NULL,
    symbols TEXT NOT NULL, missing TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE research_sets (
    id TEXT PRIMARY KEY, universe_id TEXT NOT NULL, instant TEXT NOT NULL,
    settings TEXT NOT NULL, withheld TEXT NOT NULL, gaps INTEGER NOT NULL,
    rejected INTEGER NOT NULL, dropped INTEGER NOT NULL, tokens INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE pickers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, baseline INTEGER NOT NULL,
    settings TEXT NOT NULL, portfolio TEXT NOT NULL
) WITHOUT ROWID;
"""
_SELECT = """
SELECT r.experiment, r.run, r.repeat, r.mode, r.tick, r.instant, r.universe_id,
       r.price_set_id, r.research_set_id, r.picker_id, r.model_id, r.currency, r.value,
       r.return_since_start, r.tokens, r.status, p.baseline
FROM results r JOIN pickers p ON p.id = r.picker_id ORDER BY r.run, r.tick
"""


class ResultsError(LedgerError):
    """A run or record the results tables cannot be built from."""


@dataclass(frozen=True)
class ResultRow:
    """One row of `results`, and whether its picker configuration is a baseline."""

    experiment: str
    run: str
    repeat: int
    mode: str
    tick: int
    instant: str
    universe_id: str | None
    price_set_id: str | None
    research_set_id: str | None
    picker_id: str
    model_id: str | None
    currency: str
    value: Decimal | None
    return_since_start: Decimal | None
    tokens: int
    status: str
    baseline: bool


@contextmanager
def results_index(data: DataDir) -> Iterator[sqlite3.Connection]:
    """A connection to an index whose results tables match the files, under the index lock.

    The lock is held while the connection is open, so no writer or rebuild replaces the
    file under a reader."""
    with index_lock(data):
        connection = sqlite3.connect(current_index(data, held=True), autocommit=False)
        try:
            if not _fresh(connection):
                _rebuild(connection)
            yield connection
        finally:
            connection.close()


def result_rows(connection: sqlite3.Connection) -> list[ResultRow]:
    """Every row of `results`, by run then tick."""
    rows = connection.execute(_SELECT).fetchall()
    return [
        ResultRow(
            experiment=row[0],
            run=row[1],
            repeat=row[2],
            mode=row[3],
            tick=row[4],
            instant=row[5],
            universe_id=row[6],
            price_set_id=row[7],
            research_set_id=row[8],
            picker_id=row[9],
            model_id=row[10],
            currency=row[11],
            value=_decimal(row[12]),
            return_since_start=_decimal(row[13]),
            tokens=row[14],
            status=row[15],
            baseline=bool(row[16]),
        )
        for row in rows
    ]


def _decimal(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)


def _sources(connection: sqlite3.Connection) -> str:
    rows = connection.execute("SELECT kind, partition, size FROM sources ORDER BY kind, partition")
    return digest({"sources": [list(row) for row in rows]})


def _fresh(connection: sqlite3.Connection) -> bool:
    try:
        row = connection.execute("SELECT schema_version, sources FROM results_meta").fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row == (SCHEMA_VERSION, _sources(connection)))


def _rebuild(connection: sqlite3.Connection) -> None:
    """Drops the tables and builds them again from the index's records; one transaction."""
    for table in _TABLES:
        connection.execute(_DROP + table)
    for statement in _SCHEMA.split(";"):
        if statement.strip():
            connection.execute(statement)
    runs = _runs(connection)
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_cells(row) for run in runs for row in _run_rows(run)],
    )
    connection.executemany(
        "INSERT OR IGNORE INTO pickers VALUES (?, ?, ?, ?, ?, ?)",
        [_picker(run) for run in runs],
    )
    _filed(connection)
    connection.execute(
        "INSERT INTO results_meta VALUES (?, ?)", (SCHEMA_VERSION, _sources(connection))
    )
    connection.commit()


def _runs(connection: sqlite3.Connection) -> list[RunHistory]:
    """Every run's events, in file order within a tick, runs by ID."""
    grouped: dict[str, list[Event]] = {}
    for (body,) in connection.execute(
        "SELECT body FROM records WHERE kind = 'events' ORDER BY partition, line"
    ):
        event = Event.from_record(json.loads(body))
        grouped.setdefault(event.run, []).append(event)
    return [
        RunHistory(run, tuple(sorted(events, key=lambda e: e.tick)))
        for run, events in sorted(grouped.items())
    ]


def _field(run: RunHistory, name: str, kind: type, default: Any) -> Any:
    """A run event's field, or `default` if it has none; a field of another type raises."""
    data = run.events[0].data
    if name not in data:
        return default
    value = data[name]
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ResultsError(f"run {run.run}: its run event's `{name}` is not usable: {value!r}")
    return value


def _picker_id(run: RunHistory) -> str:
    return str(_field(run, "picker", str, run.run))


def _picker(run: RunHistory) -> tuple[Any, ...]:
    return (
        _picker_id(run),
        _field(run, "name", str, run.run),
        _field(run, "kind", str, ""),
        int(run.baseline),
        encode_json(_field(run, "settings", dict, {})),
        encode_json(_field(run, "portfolio", dict, {})),
    )


def _run_rows(run: RunHistory) -> list[ResultRow]:
    mode = REPLAY if _field(run, "replay", bool, False) else LIVE
    repeat, picker = _field(run, "repeat", int, 1), _picker_id(run)
    start = read_money(run.events[0].data, "starting_cash")
    by_tick: dict[int, dict[str, Event]] = {}
    for event in run.events[1:]:
        by_tick.setdefault(event.tick, {})[event.step] = event
    rows: list[ResultRow] = []
    for tick, steps in by_tick.items():
        skipped = TICK in steps and steps[TICK].data.get("skipped") is True
        if TICK not in steps or not (skipped or ORDERS in steps):
            continue
        served = steps[PACKAGE].data if PACKAGE in steps else {}
        value = _value(steps.get(VALUATION))
        session = steps[SESSION].data if SESSION in steps else {}
        rows.append(
            ResultRow(
                run.experiment,
                run.run,
                repeat,
                mode,
                tick,
                format_instant(steps[TICK].at),
                _id(served, "universe"),
                _id(served, "price_set"),
                _id(served, "research_set"),
                picker,
                _model(session),
                start.currency,
                None if value is None else value.amount,
                None if value is None else _return(value.amount, start.amount),
                _tokens(session),
                _status(skipped, steps.get(ORDERS), session),
                False,
            )
        )
    return rows


def _id(served: Mapping[str, Any], name: str) -> str | None:
    value = served.get(name)
    return value if isinstance(value, str) else None


def _value(event: Event | None) -> Any:
    if event is None or event.data.get("total") is None:
        return None
    return read_money(event.data, "total")


def _return(value: Decimal, start: Decimal) -> Decimal:
    return ((value - start) / start if start else Decimal(0)).quantize(_PLACES)


def _model(session: Mapping[str, Any]) -> str | None:
    sessions = session.get("sessions")
    models = [s.get("model") for s in sessions if isinstance(s, Mapping)] if sessions else []
    named = [model for model in models if isinstance(model, str)]
    return named[-1] if named else None


def _tokens(session: Mapping[str, Any]) -> int:
    if "tokens" not in session:
        return 0
    return TokenUse.read(session["tokens"], 0).total


def _status(skipped: bool, orders: Event | None, session: Mapping[str, Any]) -> str:
    if skipped or orders is None:
        return HELD
    error = orders.data.get("error")
    if error is None:
        return DECIDED
    if error == LATE or session.get("outcome") in _HELD_SESSIONS:
        return HELD
    return FAILED


def _cells(row: ResultRow) -> tuple[Any, ...]:
    return (
        row.experiment,
        row.run,
        row.repeat,
        row.mode,
        row.tick,
        row.instant,
        row.universe_id,
        row.price_set_id,
        row.research_set_id,
        row.picker_id,
        row.model_id,
        row.currency,
        None if row.value is None else str(row.value),
        None if row.return_since_start is None else str(row.return_since_start),
        row.tokens,
        row.status,
    )


def _records(connection: sqlite3.Connection, kind: str) -> Iterator[dict[str, Any]]:
    for (body,) in connection.execute(
        "SELECT body FROM records WHERE kind = ? ORDER BY partition, line", (kind,)
    ):
        yield json.loads(body)


def _symbols(record: Mapping[str, Any], name: str) -> str:
    return " ".join(str(symbol) for symbol in record[name])


def _filed(connection: sqlite3.Connection) -> None:
    """Fills the entity tables from the filed universes, price sets, research sets and
    research outputs."""
    try:
        counts: dict[str, int] = {}
        universes: dict[str, tuple[str, str]] = {}
        for record in _records(connection, "universes"):
            universes[record["id"]] = (record["universe"], _symbols(record, "symbols"))
            counts[record["id"]] = counts.get(record["id"], 0) + 1
        connection.executemany(
            "INSERT INTO universes VALUES (?, ?, ?, ?)",
            [(uid, *universes[uid], counts[uid]) for uid in sorted(universes)],
        )
        connection.executemany(
            "INSERT OR IGNORE INTO price_sets VALUES (?, ?, ?, ?, ?)",
            [
                (
                    r["id"],
                    r["universe_id"],
                    r["instant"],
                    _symbols(r, "symbols"),
                    _symbols(r, "missing"),
                )
                for r in _records(connection, "prices")
            ],
        )
        spent = _research_tokens(connection)
        connection.executemany(
            "INSERT OR IGNORE INTO research_sets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_research_set(r, spent) for r in _records(connection, "researchsets")],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ResultsError(
            f"a filed record is not what the results tables read: {error!r}"
        ) from error


def _research_set(
    record: Mapping[str, Any], spent: Mapping[tuple[str, str], int]
) -> tuple[Any, ...]:
    gaps = record["gaps"]
    return (
        record["id"],
        record["universe_id"],
        record["instant"],
        record["settings"],
        _symbols(record, "withheld"),
        len(gaps),
        sum(1 for gap in gaps if gap["outcome"] == "rejected"),
        len(record["drops"]),
        spent.get((record["universe_id"], record["instant"]), 0),
    )


def _research_tokens(connection: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """The tokens of every research session, by the universe ID and instant it was for."""
    spent: dict[tuple[str, str], int] = {}
    for output in _records(connection, "research"):
        sessions: Sequence[Mapping[str, Any]] = output["sessions"]
        total = sum(_session_total(session) for session in sessions)
        key = (output["universe_id"], output["instant"])
        spent[key] = spent.get(key, 0) + total
    return spent


def _session_total(session: Mapping[str, Any]) -> int:
    return TokenUse.read(session["tokens"], 0).total
