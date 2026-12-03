import io
import shutil
from pathlib import Path

import pytest

from devtools import doctor, repo
from devtools.checks import versions
from tests.conftest import REPO


def run(verb: str) -> tuple[int, str]:
    out = io.StringIO()
    code = doctor.doctor(REPO, out) if verb == "doctor" else doctor.deps(REPO, out)
    return code, out.getvalue()


def test_doctor_passes_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UV_OFFLINE", "1")
    code, out = run("doctor")
    assert code == 0
    assert out.endswith("the environment matches uv.lock\n")


def test_doctor_reports_each_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(versions, "interpreter_errors", lambda root: ["wrong Python"])
    code, out = run("doctor")
    assert code == 1
    assert "gap   git is not on PATH" in out
    assert "gap   wrong Python" in out
    assert "note  gh is not on PATH" in out


def test_doctor_reports_a_failing_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo, "run", lambda args, cwd, env=None: repo.Result(2, "no network\n"))
    code, out = run("doctor")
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
    assert run("deps") == (0, "ruff v1 (latest: v2)\n")
    assert calls == [["uv", "tree", "--outdated", "--depth", "1", "--frozen"]]
