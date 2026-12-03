"""Shared test helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CONFIG = REPO / "pyproject.toml"

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def write(root: Path, files: dict[str, str]) -> Path:
    """Writes files under root, making their directories."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def git(cwd: Path, *args: str) -> str:
    """Runs git with a fixed identity and no user config; fails the test on error."""
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**os.environ, **GIT_IDENTITY},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gives git in this test a fixed identity and no user config."""
    for key, value in GIT_IDENTITY.items():
        monkeypatch.setenv(key, value)


def scratch_project(root: Path, dependencies: str = "") -> Path:
    """A dependency-free uv project on the repo's pinned Python, with ./dev and devtools."""
    with CONFIG.open("rb") as handle:
        pin = tomllib.load(handle)["project"]["requires-python"]
    project = (
        f'[project]\nname = "scratch"\nversion = "0"\nrequires-python = "{pin}"\n'
        f"dependencies = [{dependencies}]\n\n[tool.uv]\npackage = false\n"
    )
    write(root, {"pyproject.toml": project, ".gitignore": ".venv/\n__pycache__/\n"})
    shutil.copy2(REPO / "dev", root / "dev")
    shutil.copytree(
        REPO / "devtools", root / "devtools", ignore=shutil.ignore_patterns("__pycache__")
    )
    return root


@pytest.fixture(autouse=True)
def data_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Points `$STOCKPICKER_DATA` at a temporary directory, so no test touches the default."""
    path = tmp_path_factory.mktemp("stockpicker-data")
    monkeypatch.setenv("STOCKPICKER_DATA", str(path))
    return path
