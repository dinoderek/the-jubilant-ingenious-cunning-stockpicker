from pathlib import Path

import pytest

from devtools import baseline
from devtools.baseline import Finding

A = Finding("a.py", "E501", "line 1: too long")
B = Finding("a.py", "E501", "line 2: too long")


def test_a_finding_with_no_row_fails() -> None:
    assert baseline.compare([A], {}) == [str(A)]


def test_no_findings_and_no_rows_passes() -> None:
    assert baseline.compare([], {}) == []


def test_findings_within_their_row_pass() -> None:
    assert baseline.compare([A, B], {("a.py", "E501"): 2}) == []


def test_findings_above_their_row_fail() -> None:
    errors = baseline.compare([A, B], {("a.py", "E501"): 1})
    assert errors == ["a.py: E501: 2 findings, the baseline allows 1; fix the new ones"]


def test_a_row_above_its_findings_fails_until_it_shrinks() -> None:
    errors = baseline.compare([A], {("a.py", "E501"): 2})
    assert len(errors) == 1
    assert "lower or delete the row" in errors[0]


def test_a_row_with_no_findings_left_fails() -> None:
    assert "1 but 0 remain" in baseline.compare([], {("a.py", "E501"): 1})[0]


def test_load_reads_rows_and_skips_comments(tmp_path: Path) -> None:
    path = tmp_path / "b.tsv"
    path.write_text("# comment\n\na.py\tE501\t2\n", encoding="utf-8")
    assert baseline.load(path) == {("a.py", "E501"): 2}


def test_a_missing_baseline_is_empty(tmp_path: Path) -> None:
    assert baseline.load(tmp_path / "none.tsv") == {}


@pytest.mark.parametrize("row", ["a.py\tE501", "a.py\tE501\tx", "a.py\tE501\t0"])
def test_malformed_rows_are_errors(tmp_path: Path, row: str) -> None:
    path = tmp_path / "b.tsv"
    path.write_text(row + "\n", encoding="utf-8")
    assert baseline.check([], path)[0].startswith("b.tsv:1:")


def test_duplicate_rows_are_errors(tmp_path: Path) -> None:
    path = tmp_path / "b.tsv"
    path.write_text("a.py\tE501\t1\na.py\tE501\t1\n", encoding="utf-8")
    with pytest.raises(baseline.BaselineError, match="duplicate"):
        baseline.load(path)
