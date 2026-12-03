"""Integration: `./dev worktree create|release` in a scratch clone of a local bare remote."""

import io
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from devtools import worktree
from tests.conftest import GIT_IDENTITY, REPO, git, write

SCRATCH_PROJECT = """\
[project]
name = "scratch"
version = "0"
requires-python = "==3.14.*"

[tool.uv]
package = false
"""


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """No network for uv, a fixed git identity, and a gh that knows no PR."""
    bin_dir = tmp_path / "bin"
    write(bin_dir, {"gh": "#!/bin/sh\nexit 1\n"})
    (bin_dir / "gh").chmod(0o755)
    values = {
        **GIT_IDENTITY,
        "UV_OFFLINE": "1",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def fake_gh(tmp_path: Path, output: str) -> None:
    write(tmp_path / "bin", {"gh": f"#!/bin/sh\necho '{output}'\n"})


@pytest.fixture
def clone(tmp_path: Path, env: dict[str, str]) -> Path:
    """A clone of a bare remote whose main holds ./dev and a dependency-free project."""
    del env
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "--quiet", "-b", "main")
    write(seed, {"pyproject.toml": SCRATCH_PROJECT, ".gitignore": ".venv/\n__pycache__/\n"})
    shutil.copy2(REPO / "dev", seed / "dev")
    shutil.copytree(
        REPO / "devtools", seed / "devtools", ignore=shutil.ignore_patterns("__pycache__")
    )
    subprocess.run(["uv", "lock", "--quiet", "--offline"], cwd=seed, check=True)
    git(seed, "add", ".")
    git(seed, "commit", "--quiet", "-m", "seed")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "--quiet", "origin", "main")
    work = tmp_path / "work"
    work.mkdir()
    git(work, "clone", "--quiet", str(remote), "app")
    # The remote moves on after the clone: create must branch from it, not the stale local main.
    write(seed, {"later.txt": "later\n"})
    git(seed, "add", ".")
    git(seed, "commit", "--quiet", "-m", "later")
    git(seed, "push", "--quiet", "origin", "main")
    return work / "app"


def dev(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["./dev", *args], cwd=cwd, capture_output=True, text=True, check=False, timeout=300
    )


def test_create_and_release_through_dev(tmp_path: Path, clone: Path) -> None:
    created = dev(clone, "worktree", "create", "feature/x")
    assert created.returncode == 0, created.stderr
    target = tmp_path / "work" / "app-worktrees" / "feature-x"
    assert f"worktree {target} on branch feature/x from origin/main" in created.stdout
    assert not target.is_relative_to(clone)
    assert git(target, "rev-parse", "HEAD") == git(tmp_path / "seed", "rev-parse", "HEAD")
    assert git(target, "branch", "--show-current") == "feature/x"
    assert (target / ".venv").is_dir()
    assert (target / "later.txt").exists()

    first = dev(clone, "worktree", "release", "feature/x")
    assert first.returncode == 0, first.stderr
    assert f"removed worktree {target}" in first.stdout
    assert not target.exists()
    second = dev(clone, "worktree", "release", "feature/x")
    assert second.returncode == 0, second.stderr
    assert "nothing to release" in second.stdout


def test_create_checks_out_an_existing_branch_as_it_is(clone: Path) -> None:
    git(clone, "branch", "resumed", "HEAD")
    out = io.StringIO()
    worktree.create(clone, "resumed", out)
    target = worktree.worktree_path(clone, "resumed")
    assert "on existing branch resumed" in out.getvalue()
    assert git(target, "rev-parse", "HEAD") == git(clone, "rev-parse", "main")


def test_release_deletes_a_merged_branch(clone: Path) -> None:
    git(clone, "pull", "--quiet", "--ff-only")
    out = io.StringIO()
    worktree.create(clone, "done", out)
    worktree.release(clone, "done", out)
    assert "deleted branch done" in out.getvalue()
    assert git(clone, "branch", "--list", "done") == ""


def test_release_keeps_an_unmerged_branch_without_a_merged_pr(clone: Path) -> None:
    out = io.StringIO()
    worktree.create(clone, "open", out)
    worktree.release(clone, "open", out)
    assert "kept branch open: it is not merged and has no merged PR" in out.getvalue()
    assert git(clone, "branch", "--list", "open") != ""


def test_release_deletes_a_branch_its_pr_squash_merged(tmp_path: Path, clone: Path) -> None:
    out = io.StringIO()
    worktree.create(clone, "squashed", out)
    tip = git(clone, "rev-parse", "squashed")
    fake_gh(tmp_path, f"MERGED {tip}")
    worktree.release(clone, "squashed", out)
    assert "deleted branch squashed: its PR merged it" in out.getvalue()


def test_release_keeps_a_branch_with_commits_after_its_pr(tmp_path: Path, clone: Path) -> None:
    out = io.StringIO()
    worktree.create(clone, "moved", out)
    fake_gh(tmp_path, "MERGED " + "0" * 40)
    worktree.release(clone, "moved", out)
    assert "it has commits after its merged PR (0000000)" in out.getvalue()


def test_release_prunes_a_worktree_whose_folder_is_gone(clone: Path) -> None:
    out = io.StringIO()
    worktree.create(clone, "gone", out)
    shutil.rmtree(worktree.worktree_path(clone, "gone"))
    worktree.release(clone, "gone", out)
    assert "already gone" in out.getvalue()


def test_release_refuses_the_main_checkout(clone: Path) -> None:
    with pytest.raises(worktree.WorktreeError, match="is the main checkout"):
        worktree.release(clone, "main", io.StringIO())


def test_release_keeps_a_worktree_with_changes(clone: Path) -> None:
    out = io.StringIO()
    worktree.create(clone, "dirty", out)
    write(worktree.worktree_path(clone, "dirty"), {"later.txt": "changed\n"})
    with pytest.raises(worktree.WorktreeError, match="worktree kept"):
        worktree.release(clone, "dirty", out)


def test_create_fails_when_provisioning_fails(clone: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worktree, "PROVISION", ["false"])
    with pytest.raises(worktree.WorktreeError, match="false in"):
        worktree.create(clone, "unprovisioned", io.StringIO())


def test_create_again_after_a_failed_provision_provisions_the_same_worktree(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(worktree, "PROVISION", ["false"])
        with pytest.raises(worktree.WorktreeError):
            worktree.create(clone, "retry", io.StringIO())
    out = io.StringIO()
    worktree.create(clone, "retry", out)
    target = worktree.worktree_path(clone, "retry")
    assert f"worktree {target} already has branch retry" in out.getvalue()
    assert (target / ".venv").is_dir()


def test_create_needs_a_remote_default_branch(tmp_path: Path, env: dict[str, str]) -> None:
    del env
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    git(lonely, "init", "--quiet", "-b", "main")
    git(lonely, "commit", "--quiet", "--allow-empty", "-m", "x")
    git(lonely, "remote", "add", "origin", str(tmp_path / "empty.git"))
    git(tmp_path, "init", "--quiet", "--bare", str(tmp_path / "empty.git"))
    with pytest.raises(worktree.WorktreeError, match="did not report its default branch"):
        worktree.create(lonely, "x", io.StringIO())
