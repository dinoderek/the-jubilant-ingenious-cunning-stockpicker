"""`./dev`: one command per job."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TextIO

from devtools import doctor, lanes, repo, worktree
from devtools.checks import CHECKS

USAGE = """\
usage: ./dev <verb> [args]

  doctor                     report what stops the verbs and lanes running here
  test                       run every required lane in parallel, with no fail-fast
  test <lane>...             run the named lanes, extra ones included
  test for <path>...         run the required lanes those paths trigger
  worktree create <branch>   branch from origin's default branch into a provisioned worktree
  worktree release <branch>  remove the branch's worktree, and the branch once merged
  deps                       list direct dependencies with newer releases
  check <name> [args]        run one gate check; the lanes in scripts/lanes.tsv call these
"""


def test(root: Path, args: list[str], out: TextIO, err: TextIO) -> int:
    try:
        selected = lanes.select(lanes.load(root / lanes.REGISTRY), args)
    except lanes.RegistryError as error:
        err.write(f"dev: {error}\n")
        return 2
    return lanes.run_all(selected, root, out)


def check(root: Path, args: list[str], out: TextIO, err: TextIO) -> int:
    if not args or args[0] not in CHECKS:
        err.write(f"dev: check needs one of: {', '.join(CHECKS)}\n")
        return 2
    errors = CHECKS[args[0]](root, args[1:])
    for line in errors:
        out.write(f"{line}\n")
    if errors:
        out.write(f"{args[0]}: {len(errors)} problem(s)\n")
        return 1
    out.write(f"{args[0]}: ok\n")
    return 0


def worktrees(root: Path, args: list[str], out: TextIO, err: TextIO) -> int:
    if len(args) != len(("action", "branch")) or args[0] not in ("create", "release"):
        err.write("usage: ./dev worktree create|release <branch>\n")
        return 2
    action = worktree.create if args[0] == "create" else worktree.release
    try:
        action(root, args[1], out)
    except worktree.WorktreeError as error:
        err.write(f"dev: {error}\n")
        return 1
    return 0


def main(
    argv: list[str],
    root: Path = repo.ROOT,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Runs one verb; with none it prints the usage and does nothing else."""
    out, err = out or sys.stdout, err or sys.stderr
    if not argv or argv[0] in ("help", "-h", "--help"):
        out.write(USAGE)
        return 0
    verb, args = argv[0], argv[1:]
    if verb == "doctor":
        return doctor.doctor(root, out)
    if verb == "deps":
        return doctor.deps(root, out)
    handlers = {"test": test, "check": check, "worktree": worktrees}
    if verb not in handlers:
        err.write(f"dev: unknown verb {verb}\n{USAGE}")
        return 2
    return handlers[verb](root, args, out, err)
