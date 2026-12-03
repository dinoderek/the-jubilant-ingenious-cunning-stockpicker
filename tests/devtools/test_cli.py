import io
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from devtools import cli, repo
from devtools.checks import versions
from tests.conftest import REPO, write


def run(argv: list[str], root: Path = REPO) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, root, out, err)
    return code, out.getvalue(), err.getvalue()


def test_dev_with_no_verb_prints_only_its_usage() -> None:
    done = subprocess.run(
        ["./dev"],
        cwd=REPO,
        env={**os.environ, "UV_OFFLINE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout == cli.USAGE
    assert "worktree create" in done.stdout
    assert "worktree release" in done.stdout


def test_help_prints_the_usage() -> None:
    assert run(["help"]) == (0, cli.USAGE, "")


def test_an_unknown_verb_fails_with_the_usage() -> None:
    code, _, err = run(["nope"])
    assert code == 2
    assert err == f"dev: unknown verb nope\n{cli.USAGE}"


def test_check_runs_one_check() -> None:
    assert run(["check", "versions"]) == (0, "versions: ok\n", "")


def test_check_reports_problems(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "x = 1\n" * 3})
    code, out, _ = run(["check", "file-length", "--max", "2"], tmp_path)
    assert code == 1
    assert out == "a.py: lines: 3 lines > 2\nfile-length: 1 problem(s)\n"


def test_check_needs_a_known_name() -> None:
    code, _, err = run(["check", "nope"])
    assert code == 2
    assert err.startswith("dev: check needs one of: format, lint")


def test_test_runs_the_selected_lanes(tmp_path: Path) -> None:
    write(tmp_path, {"scripts/lanes.tsv": "ok\trequired\t*\tpython -c pass\n"})
    code, out, _ = run(["test", "for", "x.py"], tmp_path)
    assert code == 0
    assert "pass  ok" in out


def test_test_rejects_an_unknown_lane(tmp_path: Path) -> None:
    write(tmp_path, {"scripts/lanes.tsv": "ok\trequired\t*\tpython -c pass\n"})
    assert run(["test", "nope"], tmp_path)[0] == 2


@pytest.mark.parametrize("args", [["worktree"], ["worktree", "make", "x"], ["worktree", "create"]])
def test_worktree_needs_an_action_and_a_branch(args: list[str]) -> None:
    code, _, err = run(args)
    assert code == 2
    assert err == "usage: ./dev worktree create|release <branch>\n"


def test_worktree_reports_a_git_failure(tmp_path: Path) -> None:
    code, _, err = run(["worktree", "release", "x"], tmp_path)
    assert code == 1
    assert err.startswith("dev: git rev-parse")


def test_doctor_passes_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UV_OFFLINE", "1")
    code, out, _ = run(["doctor"])
    assert code == 0
    assert out.endswith("the environment matches uv.lock\n")


def test_doctor_reports_each_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(versions, "interpreter_errors", lambda root: ["wrong Python"])
    code, out, _ = run(["doctor"])
    assert code == 1
    assert "gap   git is not on PATH" in out
    assert "gap   wrong Python" in out
    assert "note  gh is not on PATH" in out


def test_doctor_reports_a_failing_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo, "run", lambda args, cwd, env=None: repo.Result(2, "no network\n"))
    code, out, _ = run(["doctor"])
    assert code == 1
    assert "gap   uv sync --frozen failed: no network" in out


def test_dev_doctor_runs_without_syncing_first() -> None:
    script = (REPO / "dev").read_text(encoding="utf-8")
    assert '[ "$1" = doctor ]' in script


def test_deps_reports_what_uv_says(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> repo.Result:
        calls.append(args)
        return repo.Result(0, "ruff v1 (latest: v2)\n")

    monkeypatch.setattr(repo, "run", fake)
    assert run(["deps"]) == (0, "ruff v1 (latest: v2)\n", "")
    assert calls == [["uv", "tree", "--outdated", "--depth", "1", "--frozen"]]


def test_python_dash_m_devtools_runs_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["devtools"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("devtools", run_name="__main__")
    assert exited.value.code == 0
    assert capsys.readouterr().out == cli.USAGE


def test_repo_files_lists_tracked_and_untracked_files() -> None:
    listed = repo.files(REPO)
    assert "dev" in listed
    assert "devtools/cli.py" in listed
    assert not any(name.startswith(".venv/") for name in listed)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("out/x.md", True),
        ("a/out/x", True),
        ("cache.pyc", True),
        ("build/x", True),
        ("src/x", False),
    ],
)
def test_is_ignored(path: str, expected: bool) -> None:
    assert repo.is_ignored(path, ["out/", "*.pyc", "/build"]) is expected
