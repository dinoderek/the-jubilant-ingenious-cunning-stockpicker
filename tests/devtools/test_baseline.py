from pathlib import Path

import pytest

from devtools import baseline
from devtools.baseline import Finding
from tests.conftest import git, write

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
    (tmp_path / "b.tsv").write_text(row + "\n", encoding="utf-8")
    assert baseline.check([], tmp_path, "b.tsv")[0].startswith("b.tsv:1:")


def test_duplicate_rows_are_errors(tmp_path: Path) -> None:
    path = tmp_path / "b.tsv"
    path.write_text("a.py\tE501\t1\na.py\tE501\t1\n", encoding="utf-8")
    with pytest.raises(baseline.BaselineError, match="duplicate"):
        baseline.load(path)


BASELINE = "scripts/baselines/lint.tsv"


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A clone whose origin/main holds a baseline with one row of count 2."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(remote))
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "--quiet", "-b", "main")
    write(work, {BASELINE: "a.py\tE501\t2\n"})
    git(work, "add", ".")
    git(work, "commit", "--quiet", "-m", "base")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "--quiet", "origin", "main")
    git(work, "fetch", "--quiet", "origin")
    git(work, "switch", "--quiet", "-c", "change")
    return work


def findings(count: int, path: str = "a.py") -> list[Finding]:
    return [Finding(path, "E501", f"line {n}") for n in range(count)]


def test_a_baseline_that_grows_fails(checkout: Path) -> None:
    write(checkout, {BASELINE: "a.py\tE501\t3\nb.py\tE501\t1\n"})
    errors = baseline.check([*findings(3), *findings(1, "b.py")], checkout, BASELINE)
    assert errors == [
        "a.py: E501: the baseline grew from 2 to 3; baselines only shrink,"
        " and growing one is a hard stop",
        "b.py: E501: the baseline grew from 0 to 1; baselines only shrink,"
        " and growing one is a hard stop",
    ]


def test_a_baseline_that_shrinks_passes(checkout: Path) -> None:
    write(checkout, {BASELINE: "a.py\tE501\t1\n"})
    assert baseline.check(findings(1), checkout, BASELINE) == []


def test_a_committed_growth_still_fails_against_the_merge_base(checkout: Path) -> None:
    write(checkout, {BASELINE: "a.py\tE501\t3\n"})
    git(checkout, "commit", "--quiet", "-am", "grow")
    assert "grew from 2 to 3" in baseline.check(findings(3), checkout, BASELINE)[0]


def test_a_baseline_new_since_the_merge_base_counts_from_zero(checkout: Path) -> None:
    other = "scripts/baselines/types.tsv"
    write(checkout, {other: "a.py\tE501\t1\n"})
    assert "grew from 0 to 1" in baseline.check(findings(1), checkout, other)[0]


def test_growth_cannot_be_checked_without_origin(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet", "-b", "main")
    write(tmp_path, {BASELINE: ""})
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "--quiet", "-m", "x")
    errors = baseline.check([], tmp_path, BASELINE)
    assert errors[0].startswith("cannot find the merge base with origin's default branch")
