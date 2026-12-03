import io
import sys
from pathlib import Path

import pytest

from devtools import lanes
from tests.conftest import REPO, write

WAIT = """\
import sys, time
from pathlib import Path
mine, theirs = Path(sys.argv[1]), Path(sys.argv[2])
mine.touch()
deadline = time.monotonic() + 20
while not theirs.exists():
    if time.monotonic() > deadline:
        sys.exit(1)
    time.sleep(0.05)
"""

REGISTRY = """\
# comment
one\trequired\t*.py\tpython wait.py one.flag two.flag
two\trequired\tdocs/\tpython wait.py two.flag one.flag
bad\trequired\tscripts/x.tsv\tpython -c "raise SystemExit(3)"
live\textra\t*\tpython -c "print('live ran')"
"""


def registry(tmp_path: Path) -> list[lanes.Lane]:
    write(tmp_path, {"wait.py": WAIT, "scripts/lanes.tsv": REGISTRY})
    return lanes.load(tmp_path / "scripts/lanes.tsv")


def test_load_parses_rows(tmp_path: Path) -> None:
    loaded = registry(tmp_path)
    assert [lane.name for lane in loaded] == ["one", "two", "bad", "live"]
    assert loaded[1].triggers == ("docs/",)
    assert loaded[3].gate == "extra"


@pytest.mark.parametrize(
    "row",
    [
        "x\trequired\t*",
        "x\toptional\t*\tcmd",
        "x\trequired\t*\t ",
        "a\trequired\t*\tc\na\textra\t*\tc",
    ],
)
def test_malformed_registries_fail(tmp_path: Path, row: str) -> None:
    write(tmp_path, {"lanes.tsv": row + "\n"})
    with pytest.raises(lanes.RegistryError):
        lanes.load(tmp_path / "lanes.tsv")


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("*.py", "src/a/b.py", True),
        ("*.py", "b.pyc", False),
        ("docs/", "docs/a.md", True),
        ("docs/", "x/docs/a.md", True),
        ("docs/", "docs", False),
        ("docs/", "mydocs/a.md", False),
        ("scripts/x.tsv", "scripts/x.tsv", True),
        ("scripts/x.tsv", "other/scripts/x.tsv", False),
        ("*", "anything/at/all", True),
    ],
)
def test_trigger_patterns(pattern: str, path: str, expected: bool) -> None:
    assert lanes.matches(pattern, path) is expected


def test_select_defaults_to_required_lanes(tmp_path: Path) -> None:
    names = [lane.name for lane in lanes.select(registry(tmp_path), [])]
    assert names == ["one", "two", "bad"]


def test_extra_lanes_run_only_by_name(tmp_path: Path) -> None:
    loaded = registry(tmp_path)
    assert "live" not in [lane.name for lane in lanes.select(loaded, ["for", "anything.txt"])]
    assert [lane.name for lane in lanes.select(loaded, ["live", "live"])] == ["live"]


def test_select_for_paths_uses_triggers(tmp_path: Path) -> None:
    loaded = registry(tmp_path)
    assert [lane.name for lane in lanes.select(loaded, ["for", "docs/a.md"])] == ["two"]
    assert [lane.name for lane in lanes.select(loaded, ["for", "a.py", "scripts/x.tsv"])] == [
        "one",
        "bad",
    ]


def test_a_registry_change_selects_every_required_lane(tmp_path: Path) -> None:
    loaded = registry(tmp_path)
    assert len(lanes.select(loaded, ["for", lanes.REGISTRY])) == 3
    assert len(lanes.select(loaded, ["for", f"./{lanes.REGISTRY}"])) == 3


def test_select_rejects_unknown_lanes_and_empty_for(tmp_path: Path) -> None:
    loaded = registry(tmp_path)
    with pytest.raises(lanes.RegistryError, match="unknown lane: nope"):
        lanes.select(loaded, ["nope"])
    with pytest.raises(lanes.RegistryError, match="at least one path"):
        lanes.select(loaded, ["for"])


def test_argv_runs_dev_and_python_on_this_interpreter() -> None:
    assert lanes.argv("dev check docs") == [sys.executable, "-m", "devtools", "check", "docs"]
    assert lanes.argv("python -c 'x y'") == [sys.executable, "-c", "x y"]
    assert lanes.argv("ruff check .") == ["ruff", "check", "."]


def test_run_all_is_parallel_keeps_going_and_summarises(tmp_path: Path) -> None:
    # Lanes one and two each wait for the other's flag, so they pass only when
    # they run at the same time; bad fails without stopping them.
    out = io.StringIO()
    code = lanes.run_all(lanes.select(registry(tmp_path), []), tmp_path, out)
    assert code == 1
    summary = (tmp_path / lanes.RESULTS / "summary.md").read_text(encoding="utf-8")
    assert "**FAIL**: 2 of 3 lanes passed." in summary
    assert "| one | required | pass |" in summary
    assert "| two | required | pass |" in summary
    assert "| bad | required | FAIL (exit 3) |" in summary
    assert "## bad" in summary
    assert "live" not in summary
    assert (tmp_path / lanes.RESULTS / "bad.log").read_text(encoding="utf-8").endswith("exit 3\n")
    assert "FAIL  bad" in out.getvalue()


def test_run_all_exits_zero_when_every_lane_passes(tmp_path: Path) -> None:
    out = io.StringIO()
    assert lanes.run_all(lanes.select(registry(tmp_path), ["live"]), tmp_path, out) == 0
    summary = (tmp_path / lanes.RESULTS / "summary.md").read_text(encoding="utf-8")
    assert "**PASS**: 1 of 1 lanes passed." in summary
    assert "live ran" in (tmp_path / lanes.RESULTS / "live.log").read_text(encoding="utf-8")


def test_run_all_with_no_lanes_says_so(tmp_path: Path) -> None:
    out = io.StringIO()
    assert lanes.run_all([], tmp_path, out) == 0
    assert "no lane matches" in out.getvalue()


def test_a_command_that_cannot_run_fails_its_lane_without_stopping_the_rest(
    tmp_path: Path,
) -> None:
    write(tmp_path, {"plain.txt": "not executable\n"})
    blocked = lanes.Lane("blocked", "required", ("*",), "./plain.txt")
    fine = lanes.Lane("fine", "required", ("*",), "python -c pass")
    assert lanes.run_all([blocked, fine], tmp_path, io.StringIO()) == 1
    summary = (tmp_path / lanes.RESULTS / "summary.md").read_text(encoding="utf-8")
    assert "| blocked | required | FAIL (exit 126) |" in summary
    assert "| fine | required | pass |" in summary


def test_a_missing_command_fails_its_lane(tmp_path: Path) -> None:
    lane = lanes.Lane("ghost", "required", ("*",), "no-such-command-anywhere")
    result = lanes.run_lane(lane, tmp_path, tmp_path)
    assert result.code == 127
    assert not result.passed


def test_ci_runs_the_default_lanes_and_keeps_their_results() -> None:
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    runs = [line.strip() for line in workflow.splitlines() if line.strip().startswith("- run:")]
    assert runs == ["- run: ./dev test"]
    assert "name: test-ai-results" in workflow
    assert f"path: {lanes.RESULTS}/" in workflow
    assert "if: always()" in workflow
