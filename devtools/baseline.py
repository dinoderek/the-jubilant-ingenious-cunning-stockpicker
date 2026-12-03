"""Shrink-only baselines: violations a lane tolerates, per file and rule.

A baseline file has tab-separated rows `path  rule  count`; `#` starts a
comment. A lane fails when a file has more findings of a rule than its row
allows (no row allows none), and also when it has fewer, until the row is
lowered or deleted. In a git checkout it also fails when a row is new or
higher than at the merge base with origin's default branch: rows only shrink.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from devtools import repo

COLUMNS = 3  # path, rule, count


@dataclass(frozen=True)
class Finding:
    """One violation: the file, the rule it breaks, and what is wrong."""

    path: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.rule}: {self.message}"


class BaselineError(ValueError):
    """A malformed baseline file."""


def parse(text: str, name: str) -> dict[tuple[str, str], int]:
    """A baseline's rows by (path, rule)."""
    rows: dict[tuple[str, str], int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != COLUMNS or not fields[2].isdigit() or int(fields[2]) < 1:
            raise BaselineError(f"{name}:{number}: want `path<TAB>rule<TAB>count>0`")
        key = (fields[0], fields[1])
        if key in rows:
            raise BaselineError(f"{name}:{number}: duplicate row for {fields[0]} {fields[1]}")
        rows[key] = int(fields[2])
    return rows


def load(path: Path) -> dict[tuple[str, str], int]:
    """Reads a baseline file; a missing file is an empty baseline."""
    if not path.exists():
        return {}
    return parse(path.read_text(encoding="utf-8"), path.name)


def merge_base(root: Path) -> str:
    """The commit where this branch left origin's default branch."""
    head = repo.run(["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], cwd=root)
    candidates = [head.output.strip()] if head.code == 0 else []
    for ref in [*candidates, "refs/remotes/origin/main"]:
        found = repo.run(["git", "merge-base", "HEAD", ref], cwd=root)
        if found.code == 0:
            return found.output.strip()
    raise BaselineError(
        "cannot find the merge base with origin's default branch, so cannot tell whether"
        " a baseline grew; fetch origin (in CI, check out with full history)"
    )


def base_rows(root: Path, rel: str) -> dict[tuple[str, str], int] | None:
    """The baseline's rows at the merge base; None outside a git checkout."""
    if not (root / ".git").exists():
        return None
    base = merge_base(root)
    if repo.run(["git", "cat-file", "-e", f"{base}:{rel}"], cwd=root).code != 0:
        return {}
    shown = repo.run(["git", "show", f"{base}:{rel}"], cwd=root)
    return parse(shown.output, f"{rel} at {base[:7]}")


def grown(rows: dict[tuple[str, str], int], base: dict[tuple[str, str], int]) -> list[str]:
    """Rows that are new or higher than at the merge base."""
    return [
        f"{path}: {rule}: the baseline grew from {base.get((path, rule), 0)} to {count};"
        " baselines only shrink, and growing one is a hard stop"
        for (path, rule), count in sorted(rows.items())
        if count > base.get((path, rule), 0)
    ]


def compare(findings: list[Finding], rows: dict[tuple[str, str], int]) -> list[str]:
    """The lane's errors: findings above their row, and rows above their findings."""
    counts = Counter((f.path, f.rule) for f in findings)
    errors: list[str] = []
    for finding in findings:
        allowed = rows.get((finding.path, finding.rule), 0)
        if allowed == 0:
            errors.append(str(finding))
    for key, count in sorted(counts.items()):
        allowed = rows.get(key, 0)
        if 0 < allowed < count:
            errors.append(
                f"{key[0]}: {key[1]}: {count} findings, the baseline allows {allowed};"
                " fix the new ones"
            )
    for key, allowed in sorted(rows.items()):
        count = counts.get(key, 0)
        if count < allowed:
            errors.append(
                f"{key[0]}: {key[1]}: the baseline allows {allowed} but {count} remain;"
                " lower or delete the row (baselines only shrink)"
            )
    return errors


def check(findings: list[Finding], root: Path, rel: str) -> list[str]:
    """Compares findings with the baseline at root/rel, and the baseline with its base."""
    try:
        rows = load(root / rel)
        base = base_rows(root, rel)
    except BaselineError as err:
        return [str(err)]
    return compare(findings, rows) + (grown(rows, base) if base is not None else [])
