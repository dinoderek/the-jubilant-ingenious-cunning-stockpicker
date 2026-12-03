"""Repository helpers shared by the dev verbs and the gate checks.

Standard library only: `./dev` with no verb runs before any environment exists.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Result:
    """A finished command: its exit code and combined output."""

    code: int
    output: str


def run(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> Result:
    """Runs a command without a shell, capturing stdout and stderr together."""
    merged = {**os.environ, **(env or {})}
    try:
        done = subprocess.run(
            args,
            cwd=cwd,
            env=merged,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    except FileNotFoundError as err:
        return Result(127, f"{args[0]}: not found ({err})")
    except OSError as err:
        return Result(126, f"{args[0]}: cannot run ({err})")
    return Result(done.returncode, done.stdout)


def files(root: Path) -> list[str]:
    """Lists the repository's files, relative to root, with / separators.

    In a git checkout these are the tracked files plus untracked ones git does
    not ignore; elsewhere (a test fixture) every file the root .gitignore does
    not cover, outside .git.
    """
    if (root / ".git").exists():
        listed = run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root
        )
        if listed.code == 0:
            names = sorted({n for n in listed.output.split("\0") if n})
            return [n for n in names if (root / n).is_file() or (root / n).is_symlink()]
    patterns = ignored_patterns(root)
    found: list[str] = []
    for current, dirs, names in os.walk(root):
        base = Path(current).relative_to(root)
        dirs[:] = [
            d for d in dirs if d != ".git" and not is_ignored((base / d).as_posix(), patterns)
        ]
        found += [(base / n).as_posix() for n in names]
    return sorted(r for r in found if not is_ignored(r, patterns))


def read_text(path: Path) -> str | None:
    """The file's text, or None for a binary or unreadable file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError, OSError:
        return None


def ignored_patterns(root: Path) -> list[str]:
    """The root .gitignore's patterns, without comments or negations."""
    text = read_text(root / ".gitignore") or ""
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith(("#", "!"))]


def is_ignored(rel: str, patterns: list[str]) -> bool:
    """Whether a repo path falls under a .gitignore pattern (a simple matcher)."""
    parts = rel.strip("/").split("/")
    for pattern in patterns:
        bare = pattern.strip("/")
        if "/" in bare:
            if fnmatch.fnmatch(rel.strip("/"), bare) or rel.startswith(bare + "/"):
                return True
            continue
        if any(fnmatch.fnmatch(part, bare) for part in parts):
            return True
    return False
