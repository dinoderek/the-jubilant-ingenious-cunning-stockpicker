import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import rebuild_index
from stockpicker.core.records import append_jsonl
from stockpicker.ledger.events import Event, LedgerError, run_event
from stockpicker.ledger.store import LOCK_FILE, Ledger, LedgerConflictError
from tests.stockpicker.ledger.scripted import AT, START, record_script, script, usd


def files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted((root / "events").iterdir())
    }


def answers(ledger: Ledger) -> list[object]:
    return [
        ledger.runs(),
        ledger.events("r1"),
        ledger.events("r2"),
        ledger.events("r1", tick=2),
        ledger.events("r1", until=AT[3]),
    ]


@pytest.fixture
def data(tmp_path: Path) -> DataDir:
    return DataDir(tmp_path / "data")


def test_events_come_back_in_tick_then_record_order(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    expected = [e for e in script() if e.run == "r1"]
    assert ledger.events("r1") == expected
    assert ledger.events("r1", tick=2) == [e for e in expected if e.tick == 2]
    assert ledger.events("r1", until=AT[2]) == [e for e in expected if e.tick <= 2]
    assert ledger.events("r1", until=AT[2] - timedelta(seconds=1)) == [
        e for e in expected if e.tick <= 1
    ]
    assert ledger.runs() == ["r1", "r2"]
    assert ledger.events("nobody") == []


def test_events_span_partitions(data: DataDir) -> None:
    record_script(Ledger(data))
    assert partition_index(AT[5]) != partition_index(AT[1])
    assert len(files(data.root)) == len({partition_index(e.at) for e in script()}) > 1


def test_the_same_inputs_give_byte_identical_event_files(tmp_path: Path) -> None:
    first, second = DataDir(tmp_path / "a"), DataDir(tmp_path / "b")
    record_script(Ledger(first))
    record_script(Ledger(second))
    assert files(first.root) == files(second.root)
    line = next(iter(files(first.root).values())).split(b"\n")[0]
    assert line == (
        b'{"at":"2026-12-01T21:00:00Z","data":{"created_at":"2026-12-01T09:30Z",'
        b'"experiment":"mvp","starting_cash":{"amount":"100000","currency":"USD"}},'
        b'"kind":"run","run":"r1","schema":1,"step":"run","tick":0}'
    )


def test_a_repeated_write_records_nothing_new(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = files(data.root)
    for event in script():
        assert ledger.record(event) is False
    assert files(data.root) == before
    assert ledger.events("r1") == [e for e in script() if e.run == "r1"]


def test_a_conflicting_write_is_refused(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = files(data.root)
    changed = Event("r1", 2, "briefing", "briefing", AT[2], {"cash": "1"})
    with pytest.raises(LedgerConflictError, match="run r1 tick 2 step briefing"):
        ledger.record(changed)
    assert files(data.root) == before


def test_a_run_begins_with_its_run_event(data: DataDir) -> None:
    ledger = Ledger(data)
    with pytest.raises(LedgerError, match="has no run event"):
        ledger.record(Event("r1", 1, "tick", "tick", AT[1]))
    with pytest.raises(LedgerError, match="has no run event"):
        ledger.record(Event("r1", 0, "run", "other", START))
    assert ledger.record(run_event("r1", START, usd("1")))
    with pytest.raises(LedgerError, match="already has its run event"):
        ledger.record(Event("r1", 0, "again", "run", START, {}))
    assert ledger.record(Event("r1", 0, "config", "config", START, {"k": 1}))


def test_events_of_a_tick_share_its_time_and_ticks_run_forward(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    with pytest.raises(LedgerError, match="tick 2 is at another time"):
        ledger.record(Event("r1", 2, "late", "note", AT[2] + timedelta(seconds=1)))
    with pytest.raises(LedgerError, match="out of order"):
        ledger.record(Event("r1", 6, "tick", "tick", AT[5] - timedelta(seconds=1)))
    with pytest.raises(LedgerError, match="out of order"):
        ledger.record(Event("r2", 2, "tick", "tick", AT[1] - timedelta(seconds=1)))
    with pytest.raises(LedgerError, match="tick 0 is at another time"):
        ledger.record(Event("r2", 0, "note", "note", START - timedelta(days=1)))
    assert ledger.record(Event("r2", 7, "tick", "tick", AT[5]))  # gaps in sequence are fine
    with pytest.raises(LedgerError, match="out of order"):
        ledger.record(Event("r2", 4, "tick", "tick", AT[5] + timedelta(seconds=1)))
    assert ledger.record(Event("r2", 4, "tick", "tick", AT[4]))


def test_an_event_before_the_epoch_is_refused(data: DataDir) -> None:
    with pytest.raises(LedgerError, match="epoch"):
        Ledger(data).record(run_event("r1", datetime(1969, 12, 31, tzinfo=UTC), usd("1")))


def test_rebuilding_twice_gives_the_same_answers(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = answers(ledger)
    ledger.rebuild()
    once = answers(ledger)
    ledger.rebuild()
    assert answers(ledger) == once == before


def test_a_deleted_index_is_rebuilt_with_the_same_answers(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = answers(ledger)
    data.index_path.unlink()
    assert answers(Ledger(data)) == before
    assert data.index_path.exists()


def test_an_index_that_is_not_a_database_is_rebuilt(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = answers(ledger)
    data.index_path.write_text("junk " * 1000)
    assert answers(ledger) == before


def test_an_index_rebuilt_without_the_ledger_table_gets_it_back(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    before = answers(ledger)
    rebuild_index(data)
    assert answers(ledger) == before


def test_a_line_appended_behind_the_index_is_seen(data: DataDir) -> None:
    ledger = record_script(Ledger(data))
    extra = Event("r2", 2, "tick", "tick", AT[2])
    append_jsonl(data.partition_path("events", AT[2]), extra.to_record())  # as if a crash
    assert ledger.events("r2", tick=2) == [extra]
    assert ledger.record(extra) is False


def test_the_index_written_incrementally_matches_a_rebuild(data: DataDir) -> None:
    record_script(Ledger(data))
    tables = ("records", "sources", "ledger_events")
    incremental = dump(data.index_path, tables)
    Ledger(data).rebuild()
    assert dump(data.index_path, tables) == incremental


def dump(path: Path, tables: tuple[str, ...]) -> list[list[tuple[object, ...]]]:
    connection = sqlite3.connect(path)
    try:
        return [
            connection.execute(f"SELECT * FROM {t} ORDER BY 1, 2, 3").fetchall() for t in tables
        ]
    finally:
        connection.close()


def corrupt(data: DataDir, *records: dict[str, object]) -> Ledger:
    ledger = Ledger(data)
    ledger.record(run_event("r1", START, usd("1")))
    for record in records:
        append_jsonl(data.partition_path("events", START), record)
    return ledger


def start_record(**changes: object) -> dict[str, object]:
    return {**run_event("r1", START, usd("1")).to_record(), **changes}


@pytest.mark.parametrize(
    ("records", "message"),
    [
        ([start_record()], "recorded twice"),
        ([start_record(schema=2)], "unknown event schema 2"),
        ([start_record(tick=-1)], "tick must be"),
        ([start_record(run="r2", step="x", kind="x")], "run r2 has events but no run event"),
        ([start_record(tick=1, step="t", at="2026-12-01T20:00:00Z")], "out of order"),
        (
            [
                start_record(tick=1, step="a", at="2026-12-01T22:00:00Z"),
                start_record(tick=1, step="b", at="2026-12-01T23:00:00Z"),
            ],
            "run r1 tick 1: its time is out of order",
        ),
    ],
)
def test_a_rebuild_refuses_a_broken_ledger(
    data: DataDir, records: list[dict[str, object]], message: str
) -> None:
    ledger = corrupt(data, *records)
    with pytest.raises(LedgerError, match=message):
        ledger.events("r1")
    with pytest.raises(LedgerError, match=message):  # and keeps refusing: nothing half-built
        ledger.runs()


def test_calls_hold_a_lock_file_outside_the_partitions(data: DataDir) -> None:
    record_script(Ledger(data))
    assert (data.root / LOCK_FILE).exists()
    assert sorted(p.name for p in data.root.iterdir() if p.is_dir()) == ["events"]
