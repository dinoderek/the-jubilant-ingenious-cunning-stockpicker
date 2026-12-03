import fcntl
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import (
    INDEX_LOCK,
    current_index,
    index_lock,
    index_record,
    rebuild_index,
)
from stockpicker.core.records import RecordError, append_csv, append_jsonl

EARLY = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
LATE = datetime(2027, 3, 3, 21, 15, tzinfo=UTC)  # a later partition


def populate(data: DataDir) -> None:
    for n, instant in enumerate([EARLY, EARLY, LATE]):
        append_jsonl(data.partition_path("events", instant), {"n": n, "kind": "tick"})
    append_jsonl(data.partition_path("sessions", EARLY), {"tokens": 12})
    append_jsonl(data.partition_path("dossiers", LATE), {"symbol": "AAPL"})
    for close in ("10", "11"):
        append_csv(
            data.partition_path("bars", EARLY), ["symbol", "close"], {"symbol": "A", "close": close}
        )


def dump(path: Path) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT * FROM records ORDER BY kind, partition, line").fetchall()
    finally:
        connection.close()


def test_the_index_holds_every_record_in_file_order(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    early, late = partition_index(EARLY), partition_index(LATE)
    assert dump(rebuild_index(data)) == [
        ("bars", early, 1, '{"close":"10","symbol":"A"}'),
        ("bars", early, 2, '{"close":"11","symbol":"A"}'),
        ("dossiers", late, 1, '{"symbol":"AAPL"}'),
        ("events", early, 1, '{"kind":"tick","n":0}'),
        ("events", early, 2, '{"kind":"tick","n":1}'),
        ("events", late, 1, '{"kind":"tick","n":2}'),
        ("sessions", early, 1, '{"tokens":12}'),
    ]


def test_rebuilding_twice_gives_the_same_index(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    first = dump(rebuild_index(data))
    second = dump(rebuild_index(data))
    assert first == second
    assert len(first) == 7


def test_a_rebuild_replaces_a_stale_index_with_what_the_files_say(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    rebuild_index(data)
    connection = sqlite3.connect(data.index_path)
    connection.execute("INSERT INTO records VALUES ('events', 0, 1, 'junk')")
    connection.commit()
    connection.close()
    assert len(dump(rebuild_index(data))) == 7


def test_the_index_follows_the_files_when_they_grow(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    before = dump(rebuild_index(data))
    append_jsonl(data.partition_path("events", LATE), {"n": 3})
    after = dump(rebuild_index(data))
    assert len(after) == len(before) + 1
    assert ("events", partition_index(LATE), 2, '{"n":3}') in after


def test_an_empty_data_directory_gives_an_empty_index(tmp_path: Path) -> None:
    assert dump(rebuild_index(DataDir(tmp_path / "fresh").ensure())) == []


def test_a_data_directory_with_no_kind_directories_still_indexes(tmp_path: Path) -> None:
    root = tmp_path / "bare"
    root.mkdir()
    assert dump(rebuild_index(DataDir(root))) == []


def test_hidden_files_are_ignored_and_stray_files_are_an_error(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    (data.root / "events" / ".DS_Store").write_bytes(b"\x00")
    assert dump(rebuild_index(data)) == []
    (data.root / "events" / "notes.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(RecordError, match="not a partition file of events"):
        rebuild_index(data)


@pytest.mark.parametrize("name", ["1.jsonl", "000000001.jsonl", "0000000a.jsonl"])
def test_a_partition_name_must_be_exactly_eight_digits(tmp_path: Path, name: str) -> None:
    data = DataDir(tmp_path).ensure()
    (data.root / "events" / name).write_text("{}\n", encoding="utf-8")
    with pytest.raises(RecordError, match="not a partition file of events"):
        rebuild_index(data)


def test_the_index_has_no_date_column(tmp_path: Path) -> None:
    connection = sqlite3.connect(rebuild_index(DataDir(tmp_path).ensure()))
    try:
        columns = connection.execute("PRAGMA table_info(records)").fetchall()
    finally:
        connection.close()
    assert [(c[1], c[2]) for c in columns] == [
        ("kind", "TEXT"),
        ("partition", "INTEGER"),
        ("line", "INTEGER"),
        ("body", "TEXT"),
    ]


def test_rebuilding_creates_a_missing_data_directory(tmp_path: Path) -> None:
    assert dump(rebuild_index(DataDir(tmp_path / "absent"))) == []


def test_a_file_in_the_wrong_format_for_its_kind_is_an_error(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    (data.root / "bars" / "00000001.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(RecordError, match="not a partition file of bars"):
        rebuild_index(data)


def test_a_failed_rebuild_keeps_the_previous_index(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    good = dump(rebuild_index(data))
    (data.root / "events" / "00009999.jsonl").write_text("not json\n", encoding="utf-8")
    with pytest.raises(RecordError, match="not valid JSON"):
        rebuild_index(data)
    assert dump(data.index_path) == good
    files = sorted(p.name for p in data.root.iterdir() if p.is_file())
    assert files == [INDEX_LOCK, "index.sqlite"]  # no scratch file left behind


def test_the_current_index_is_built_when_missing(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    assert len(dump(current_index(data))) == 7


def test_the_current_index_is_reused_while_no_file_changes(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    rebuild_index(data)
    connection = sqlite3.connect(data.index_path)
    connection.execute("INSERT INTO records VALUES ('events', 0, 1, 'marker')")
    connection.commit()
    connection.close()
    assert len(dump(current_index(data))) == 8  # not rebuilt: the marker is still there


@pytest.mark.parametrize("change", ["grow", "add", "remove"])
def test_the_current_index_is_rebuilt_when_a_file_changes(tmp_path: Path, change: str) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    rebuild_index(data)
    if change == "grow":
        append_jsonl(data.partition_path("events", LATE), {"n": 3})
    elif change == "add":
        append_jsonl(data.partition_path("captures", LATE), {"n": 3})
    else:
        data.partition_path("sessions", EARLY).unlink()
    expected = {"grow": 8, "add": 8, "remove": 6}[change]
    assert len(dump(current_index(data))) == expected


def test_an_index_without_a_sources_table_is_rebuilt(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    connection = sqlite3.connect(data.index_path)
    connection.execute("CREATE TABLE records (kind, partition, line, body)")
    connection.close()
    assert len(dump(current_index(data))) == 7


def test_the_index_records_each_file_size(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    connection = sqlite3.connect(rebuild_index(data))
    try:
        sizes = {
            (kind, partition): size
            for kind, partition, size in connection.execute("SELECT * FROM sources")
        }
    finally:
        connection.close()
    path = data.partition_path("bars", EARLY)
    assert sizes[("bars", partition_index(EARLY))] == path.stat().st_size
    assert len(sizes) == 5


def test_the_current_index_works_for_a_relative_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    data = DataDir(Path("relative")).ensure()
    populate(data)
    rebuild_index(data)
    assert len(dump(current_index(data))) == 7


def test_indexing_an_appended_record_matches_a_rebuild(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    connection = sqlite3.connect(rebuild_index(data))
    try:
        for n, instant in ((5, LATE), (6, datetime(2028, 1, 1, tzinfo=UTC))):  # old file, new file
            record = {"n": n}
            append_jsonl(data.partition_path("events", instant), record)
            line = index_record(connection, data, "events", partition_index(instant), record)
            assert line == (2 if instant == LATE else 1)
        connection.commit()
        incremental = connection.execute("SELECT * FROM records ORDER BY 1, 2, 3").fetchall()
        sources = connection.execute("SELECT * FROM sources ORDER BY 1, 2").fetchall()
    finally:
        connection.close()
    before = data.index_path.stat().st_ino
    assert current_index(data) == data.index_path
    assert data.index_path.stat().st_ino == before  # still current: not rebuilt
    rebuilt = sqlite3.connect(rebuild_index(data))
    try:
        assert rebuilt.execute("SELECT * FROM records ORDER BY 1, 2, 3").fetchall() == incremental
        assert rebuilt.execute("SELECT * FROM sources ORDER BY 1, 2").fetchall() == sources
    finally:
        rebuilt.close()


def lock_is_held(data: DataDir) -> bool:
    """True if another open file cannot take the index lock now."""
    with (data.root / INDEX_LOCK).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False


@pytest.mark.parametrize("build", [rebuild_index, current_index])
def test_the_index_is_replaced_only_under_the_index_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: Callable[[DataDir], Path]
) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    replaced: list[bool] = []
    real_replace = Path.replace

    def replace(self: Path, target: Path) -> Path:
        replaced.append(lock_is_held(data))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    build(data)
    assert replaced == [True]
    assert not lock_is_held(data)


def test_a_caller_holding_the_lock_rebuilds_without_taking_it_again(tmp_path: Path) -> None:
    data = DataDir(tmp_path).ensure()
    populate(data)
    with index_lock(data):
        assert lock_is_held(data)
        assert current_index(data, held=True) == data.index_path  # would block if re-locked
        rebuild_index(data, held=True)
    assert not lock_is_held(data)
