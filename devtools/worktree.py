"""`./dev worktree create|release <branch>`.

Worktrees live outside the checkout, in `<checkout>-worktrees/` beside the
main checkout, one folder per branch with `/` turned into `-`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TextIO

from devtools import repo

PROVISION = ["uv", "sync", "--frozen"]


class WorktreeError(RuntimeError):
    """A git step failed; the message says which and why."""


def git(cwd: Path, *args: str) -> str:
    """Runs git, returning its trimmed output or raising with it."""
    done = repo.run(["git", *args], cwd=cwd, env={"GIT_TERMINAL_PROMPT": "0"})
    if done.code != 0:
        raise WorktreeError(f"git {' '.join(args)}: {done.output.strip()}")
    return done.output.strip()


def main_checkout(root: Path) -> Path:
    """The working tree that owns the repository's .git directory."""
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common).parent


def worktree_path(main: Path, branch: str) -> Path:
    """Where create puts the worktree for a branch."""
    return main.parent / f"{main.name}-worktrees" / branch.replace("/", "-")


def default_branch(main: Path) -> str:
    """The remote's default branch, asked of the remote so a stale origin/HEAD is moot."""
    for line in git(main, "ls-remote", "--symref", "origin", "HEAD").splitlines():
        if line.startswith("ref: refs/heads/"):
            return line.removeprefix("ref: refs/heads/").split()[0]
    raise WorktreeError("origin did not report its default branch")


def create(root: Path, branch: str, out: TextIO) -> None:
    """Branches from origin's default branch into a provisioned worktree.

    A local branch that already exists, such as a resumed task's, is checked
    out as it is. A worktree an earlier create left in place, say after a
    failed provision, is provisioned again.
    """
    main = main_checkout(root)
    base = default_branch(main)
    git(main, "fetch", "--quiet", "origin", base)
    target = worktree_path(main, branch)
    exists = repo.run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=main)
    held = checked_out(main, branch)
    if held is not None and held.resolve() == target.resolve():
        out.write(f"worktree {target} already has branch {branch}\n")
    elif exists.code == 0:
        git(main, "worktree", "add", "--quiet", str(target), branch)
        out.write(f"worktree {target} on existing branch {branch}\n")
    else:
        git(
            main,
            "worktree",
            "add",
            "--quiet",
            "--no-track",
            "-b",
            branch,
            str(target),
            f"origin/{base}",
        )
        out.write(f"worktree {target} on branch {branch} from origin/{base}\n")
    provisioned = repo.run(PROVISION, cwd=target)
    if provisioned.code != 0:
        raise WorktreeError(f"{' '.join(PROVISION)} in {target}: {provisioned.output.strip()}")
    out.write(f"provisioned {target} ({' '.join(PROVISION)})\n")


def checked_out(main: Path, branch: str) -> Path | None:
    """The worktree that has the branch checked out, if any."""
    current: Path | None = None
    for line in git(main, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            current = Path(line.removeprefix("worktree "))
        if line == f"branch refs/heads/{branch}":
            return current
    return None


def release(root: Path, branch: str, out: TextIO) -> None:
    """Removes the branch's worktree, then the branch if it is merged.

    Idempotent: with no worktree on the branch it changes nothing.
    """
    main = main_checkout(root)
    target = checked_out(main, branch)
    if target is None:
        out.write(f"no worktree has branch {branch} checked out; nothing to release\n")
        return
    if target.resolve() == main.resolve():
        raise WorktreeError(f"{target} is the main checkout; release only removes task worktrees")
    if target.exists():
        try:
            git(main, "worktree", "remove", str(target))
        except WorktreeError as err:
            raise WorktreeError(
                f"worktree kept (commit or discard its changes first): {err}"
            ) from err
        out.write(f"removed worktree {target}\n")
    else:
        git(main, "worktree", "prune")
        out.write(f"pruned worktree {target}, already gone\n")
    delete_branch(main, branch, out)


def delete_branch(main: Path, branch: str, out: TextIO) -> None:
    """Deletes the local branch when git sees it as merged, or its PR merged its tip."""
    if repo.run(["git", "branch", "-d", branch], cwd=main).code == 0:
        out.write(f"deleted branch {branch}\n")
        return
    tip = git(main, "rev-parse", f"refs/heads/{branch}")
    reason = pr_merged_at(main, branch, tip)
    if reason:
        out.write(f"kept branch {branch}: {reason}\n")
        return
    git(main, "branch", "-D", branch)
    out.write(f"deleted branch {branch}: its PR merged it\n")


def pr_merged_at(main: Path, branch: str, tip: str) -> str:
    """Empty when the branch's PR merged exactly tip; otherwise why not.

    A squash merge looks unmerged to git, so the PR settles it, but only while
    the branch still points at the commit the PR merged.
    """
    done = repo.run(
        [
            "gh",
            "pr",
            "view",
            branch,
            "--json",
            "state,headRefOid",
            "--jq",
            '.state + " " + .headRefOid',
        ],
        cwd=main,
    )
    state, _, head = done.output.strip().partition(" ")
    if done.code != 0 or state != "MERGED" or not head:
        return "it is not merged and has no merged PR"
    if head != tip:
        return (
            f"it has commits after its merged PR ({head[:7]});"
            " push them or delete it with git branch -D"
        )
    return ""
