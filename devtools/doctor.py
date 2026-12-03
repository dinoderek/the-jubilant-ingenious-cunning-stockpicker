"""`./dev doctor` and `./dev deps`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TextIO

from devtools import repo
from devtools.checks import versions


def doctor(root: Path, out: TextIO) -> int:
    """Reports what stops the verbs and lanes running here; never prompts.

    `./dev` starts it on the pinned Python without syncing the environment
    first, so a failing sync is reported here rather than stopping it.
    """
    gaps: list[str] = []
    for tool, why in (("git", "every verb"), ("uv", "every verb")):
        if shutil.which(tool) is None:
            gaps.append(f"{tool} is not on PATH; {why} needs it")
    if shutil.which("gh") is None:
        out.write("note  gh is not on PATH; worktree release keeps squash-merged branches\n")
    gaps += versions.interpreter_errors(root)
    if not gaps:
        synced = repo.run(["uv", "sync", "--frozen", "--quiet"], cwd=root)
        if synced.code != 0:
            gaps.append(f"uv sync --frozen failed: {synced.output.strip()}")
    for gap in gaps:
        out.write(f"gap   {gap}\n")
    if gaps:
        return 1
    out.write("ok    git, uv and the pinned Python are ready; the environment matches uv.lock\n")
    return 0


def deps(root: Path, out: TextIO) -> int:
    """Lists direct dependencies with a newer release than the lock pins."""
    done = repo.run(["uv", "tree", "--outdated", "--depth", "1", "--frozen"], cwd=root)
    out.write(done.output)
    return done.code
