"""Session transcripts: filed by instant, found by pointer, indexed as they are written."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir, partition_index
from stockpicker.core.index import current_index, rebuild_index
from stockpicker.ledger.transcripts import TranscriptError, read_transcript, record_transcript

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
    with pytest.raises(TranscriptError, match="no sessions record at"):
        read_transcript(data, pointer)
