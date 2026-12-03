"""Shrink-only baselines: violations a lane tolerates, per file and rule.

A baseline file has tab-separated rows `path  rule  count`; `#` starts a
comment. A lane fails when a file has more findings of a rule than its row
allows (no row allows none), and also when it has fewer, until the row is
lowered or deleted: rows only shrink.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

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


def load(path: Path) -> dict[tuple[str, str], int]:
    """Reads a baseline file; a missing file is an empty baseline."""
    if not path.exists():
        return {}
    rows: dict[tuple[str, str], int] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != COLUMNS or not fields[2].isdigit() or int(fields[2]) < 1:
            raise BaselineError(f"{path.name}:{number}: want `path<TAB>rule<TAB>count>0`")
        key = (fields[0], fields[1])
        if key in rows:
            raise BaselineError(f"{path.name}:{number}: duplicate row for {fields[0]} {fields[1]}")
        rows[key] = int(fields[2])
    return rows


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


def check(findings: list[Finding], baseline: Path) -> list[str]:
    """Loads the baseline and compares; a malformed file is itself an error."""
    try:
        rows = load(baseline)
    except BaselineError as err:
        return [str(err)]
    return compare(findings, rows)
