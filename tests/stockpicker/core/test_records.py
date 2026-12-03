import json
from pathlib import Path

import pytest

from stockpicker.core.records import (
    RecordError,
    append_csv,
    append_csv_rows,
    append_jsonl,
    encode_json,
    read_csv,
    read_jsonl,
)


def test_json_is_canonical_and_one_line() -> None:
    assert encode_json({"b": 1, "a": [1, 2], "é": "ü"}) == '{"a":[1,2],"b":1,"é":"ü"}'
    with pytest.raises(TypeError):
        encode_json({"x": {1, 2}})
    with pytest.raises(ValueError, match="JSON compliant"):
        encode_json({"x": float("nan")})


def test_jsonl_appends_and_reads_back_in_order(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "dir" / "0.jsonl"
    append_jsonl(path, {"n": 1})
    append_jsonl(path, {"n": 2, "a": "x"})
    assert path.read_text(encoding="utf-8") == '{"n":1}\n{"a":"x","n":2}\n'
    assert list(read_jsonl(path)) == [{"n": 1}, {"a": "x", "n": 2}]


def test_appending_never_rewrites_what_is_already_there(tmp_path: Path) -> None:
    path = tmp_path / "0.jsonl"
    append_jsonl(path, {"n": 1})
    before = path.read_bytes()
    append_jsonl(path, {"n": 2})
    assert path.read_bytes().startswith(before)


def test_appending_after_a_torn_last_line_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "0.jsonl"
    path.write_text('{"n":1}\n{"n":', encoding="utf-8")
    with pytest.raises(RecordError, match="last line is incomplete"):
        append_jsonl(path, {"n": 2})
    assert path.read_text(encoding="utf-8") == '{"n":1}\n{"n":'


def test_a_torn_csv_is_refused_for_reading_and_appending(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    path.write_text("symbol,close\nAAPL,10\nMSFT,1", encoding="utf-8")
    with pytest.raises(RecordError, match="incomplete; repair it before reading"):
        list(read_csv(path))
    with pytest.raises(RecordError, match="incomplete; repair it before appending"):
        append_csv(path, ["symbol", "close"], {"symbol": "NVDA", "close": "3"})
    assert path.read_text(encoding="utf-8") == "symbol,close\nAAPL,10\nMSFT,1"


def test_a_torn_multibyte_jsonl_line_is_a_record_error(tmp_path: Path) -> None:
    path = tmp_path / "0.jsonl"
    path.write_bytes('{"a":"é"}\n{"a":"'.encode() + "é".encode()[:1])
    records = read_jsonl(path)
    assert next(records) == {"a": "é"}
    with pytest.raises(RecordError, match=r"0\.jsonl:2: not UTF-8 text"):
        next(records)


def test_a_csv_with_bytes_that_are_not_utf8_is_a_record_error(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    path.write_bytes(b"symbol,close\nA\xffB,1\n")
    with pytest.raises(RecordError, match=r"0\.csv: not UTF-8 text at byte 14"):
        list(read_csv(path))


def test_csv_columns_must_be_distinct(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="columns must be distinct"):
        append_csv(tmp_path / "0.csv", ["a", "a"], {"a": "1"})


def test_appending_to_an_empty_file_is_fine(tmp_path: Path) -> None:
    path = tmp_path / "0.jsonl"
    path.write_bytes(b"")
    append_jsonl(path, {"n": 1})
    assert list(read_jsonl(path)) == [{"n": 1}]


def test_a_record_that_cannot_be_encoded_leaves_the_file_untouched(tmp_path: Path) -> None:
    path = tmp_path / "0.jsonl"
    append_jsonl(path, {"n": 1})
    with pytest.raises(TypeError):
        append_jsonl(path, {"n": object()})
    assert path.read_text(encoding="utf-8") == '{"n":1}\n'


@pytest.mark.parametrize("content", ['{"a":1}\nnot json\n', "[1,2]\n"])
def test_a_bad_jsonl_line_names_its_file_and_line(tmp_path: Path, content: str) -> None:
    path = tmp_path / "0.jsonl"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(
        RecordError, match=r"0\.jsonl:(2: not valid JSON|1: expected a JSON object)"
    ):
        list(read_jsonl(path))


def test_csv_writes_the_header_once_and_reads_rows_back(tmp_path: Path) -> None:
    path = tmp_path / "x" / "0.csv"
    append_csv(path, ["symbol", "close"], {"symbol": "AAPL", "close": "10.5"})
    append_csv(path, ["symbol", "close"], {"close": "11", "symbol": "MSFT, Inc."})
    assert path.read_text(encoding="utf-8") == 'symbol,close\nAAPL,10.5\n"MSFT, Inc.",11\n'
    assert list(read_csv(path)) == [
        {"symbol": "AAPL", "close": "10.5"},
        {"symbol": "MSFT, Inc.", "close": "11"},
    ]


def test_csv_refuses_a_row_or_header_that_does_not_match(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    with pytest.raises(ValueError, match="do not match columns"):
        append_csv(path, ["a", "b"], {"a": "1"})
    assert not path.exists()
    append_csv(path, ["a", "b"], {"a": "1", "b": "2"})
    with pytest.raises(RecordError, match="header does not match"):
        append_csv(path, ["a", "c"], {"a": "1", "c": "2"})


def test_an_empty_existing_csv_gets_its_header(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    path.write_text("", encoding="utf-8")
    append_csv(path, ["a"], {"a": "1"})
    assert path.read_text(encoding="utf-8") == "a\n1\n"


def test_a_ragged_csv_row_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    path.write_text("a,b\n1,2,3\n", encoding="utf-8")
    with pytest.raises(RecordError, match=r"0\.csv:2: row does not match"):
        list(read_csv(path))
    path.write_text("a,b\n1\n", encoding="utf-8")
    with pytest.raises(RecordError, match="row does not match"):
        list(read_csv(path))


def test_jsonl_round_trips_what_json_loads(tmp_path: Path) -> None:
    record = {"k": [1, {"z": None, "y": True}], "s": "line\nbreak"}
    path = tmp_path / "0.jsonl"
    append_jsonl(path, record)
    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert list(read_jsonl(path)) == [record]


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_json_constants_are_rejected_on_read(tmp_path: Path, constant: str) -> None:
    path = tmp_path / "0.jsonl"
    path.write_text(f'{{"x":1}}\n{{"x":{constant}}}\n', encoding="utf-8")
    with pytest.raises(RecordError, match=rf"0\.jsonl:2: {constant} is not valid JSON"):
        list(read_jsonl(path))


def test_csv_rows_append_in_one_write_with_one_header(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    append_csv_rows(path, ["a", "b"], [{"a": "1", "b": "2"}, {"b": "4", "a": "3"}])
    append_csv_rows(path, ["a", "b"], [{"a": "5", "b": "6"}])
    assert path.read_text(encoding="utf-8") == "a,b\n1,2\n3,4\n5,6\n"


def test_no_csv_rows_write_nothing(tmp_path: Path) -> None:
    path = tmp_path / "x" / "0.csv"
    append_csv_rows(path, ["a"], [])
    assert not path.exists()


def test_csv_rows_are_all_checked_before_any_is_written(tmp_path: Path) -> None:
    path = tmp_path / "0.csv"
    with pytest.raises(ValueError, match="do not match columns"):
        append_csv_rows(path, ["a"], [{"a": "1"}, {"b": "2"}])
    assert not path.exists()
