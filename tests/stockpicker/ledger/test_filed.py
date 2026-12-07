"""Filed records: by instant and pointer, indexed as written, and filed once by key."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import current_index, rebuild_index
from stockpicker.ledger.filed import (
    UNIVERSES,
    FiledError,
    every_filed,
    file_once,
    find_all,
    find_filed,
    find_where,
    read_filed,
    read_transcript,
    record_transcript,
)

AT = datetime(2026, 12, 1, 21, 15, tzinfo=UTC)


def test_a_transcript_comes_back_by_its_pointer(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    first = record_transcript(data, AT, {"session": 1, "events": [{"type": "system"}]})
    second = record_transcript(data, AT, {"session": 2, "events": []})
    later = record_transcript(data, AT + timedelta(days=30), {"session": 3})
    name = f"{partition_index(AT):08d}.jsonl"
    assert (first, second) == (f"sessions/{name}:1", f"sessions/{name}:2")
    assert later == f"sessions/{partition_index(AT + timedelta(days=30)):08d}.jsonl:1"
    assert read_transcript(data, first) == {"session": 1, "events": [{"type": "system"}]}
    assert read_transcript(data, second)["session"] == 2
    assert read_transcript(data, later) == {"session": 3}


def test_writing_a_transcript_keeps_the_index_current(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    rebuild_index(data)
    record_transcript(data, AT, {"session": 1})
    before = data.index_path.stat().st_ino
    current_index(data)
    assert data.index_path.stat().st_ino == before


@pytest.mark.parametrize(
    "pointer",
    [
        "sessions/00002969.jsonl:9",
        "sessions/00002969.jsonl:x",
        "events/00002969.jsonl:1",
        "nope",
        "sessions/../events/00002969.jsonl:1",
    ],
)
def test_a_pointer_to_nothing_is_an_error(tmp_path: Path, pointer: str) -> None:
    data = DataDir(tmp_path)
    record_transcript(data, AT, {"session": 1})
    assert partition_index(AT) == 2969
    with pytest.raises(FiledError, match="no sessions record at"):
        read_transcript(data, pointer)


def test_a_record_keyed_by_its_inputs_is_filed_once(tmp_path: Path) -> None:
    data = DataDir(tmp_path)

    def is_a(record: Mapping[str, Any]) -> bool:
        return record.get("key") == "a"

    assert find_filed(data, UNIVERSES, AT, is_a) is None
    first = file_once(data, UNIVERSES, AT, {"key": "a", "n": 1}, is_a)
    other = file_once(data, UNIVERSES, AT, {"key": "b"}, lambda r: r.get("key") == "b")
    size = data.partition_path(UNIVERSES, AT).stat().st_size
    again = file_once(data, UNIVERSES, AT, {"key": "a", "n": 2}, is_a)
    assert again == first
    assert again.record == {"key": "a", "n": 1}
    assert other.pointer.endswith(":2")
    assert data.partition_path(UNIVERSES, AT).stat().st_size == size
    assert read_filed(data, UNIVERSES, first.pointer) == {"key": "a", "n": 1}
    assert find_filed(data, UNIVERSES, AT + timedelta(days=30), is_a) is None


def test_filing_once_keeps_the_index_current(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    rebuild_index(data)
    file_once(data, UNIVERSES, AT, {"key": "a"}, lambda record: True)
    before = data.index_path.stat().st_ino
    current_index(data)
    assert data.index_path.stat().st_ino == before


def test_every_matching_record_of_a_partition_is_found_in_filing_order(tmp_path: Path) -> None:
    data = DataDir(tmp_path)

    def is_a(record: Mapping[str, Any]) -> bool:
        return record.get("key") == "a"

    assert find_all(data, UNIVERSES, AT, is_a) == []
    first = file_once(data, UNIVERSES, AT, {"key": "a", "n": 1}, lambda r: r.get("n") == 1)
    file_once(data, UNIVERSES, AT, {"key": "b"}, lambda r: r.get("key") == "b")
    second = file_once(data, UNIVERSES, AT, {"key": "a", "n": 2}, lambda r: r.get("n") == 2)
    assert find_all(data, UNIVERSES, AT, is_a) == [first, second]
    assert find_all(data, UNIVERSES, AT + timedelta(days=30), is_a) == []


def test_records_are_found_by_a_field_across_partitions_in_filing_order(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    later = AT + timedelta(days=30)
    file_once(data, UNIVERSES, later, {"id": "a", "n": 2}, lambda r: r.get("n") == 2)
    first = file_once(data, UNIVERSES, AT, {"id": "a", "n": 1}, lambda r: r.get("n") == 1)
    file_once(data, UNIVERSES, AT, {"id": "b", "n": 3}, lambda r: r.get("n") == 3)
    found = find_where(data, UNIVERSES, "id", "a")
    assert [f.record["n"] for f in found] == [1, 2]
    assert found[0] == first
    assert find_where(data, UNIVERSES, "id", "c") == []
    with pytest.raises(ValueError, match="identifier"):
        find_where(data, UNIVERSES, "id') = 'a' OR (1", "a")


def test_every_record_of_a_kind_is_listed_across_partitions_in_filing_order(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    assert every_filed(data, UNIVERSES) == []
    later = AT + timedelta(days=40)
    last = file_once(data, UNIVERSES, later, {"n": 2}, lambda r: r.get("n") == 2)
    first = file_once(data, UNIVERSES, AT, {"n": 1}, lambda r: r.get("n") == 1)
    record_transcript(data, AT, {"session": 1})
    assert every_filed(data, UNIVERSES) == [first, last]
