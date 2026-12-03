"""The `file-length` lane: a line limit on every code and config file."""

from __future__ import annotations

import argparse
from pathlib import Path

from devtools import baseline, repo
from devtools.lanes import matches

BASELINE = "scripts/baselines/file-length.tsv"


def findings(root: Path, limit: int, exclude: list[str]) -> list[baseline.Finding]:
    """Text files over the limit; binary files and excluded patterns are skipped."""
    found: list[baseline.Finding] = []
    for rel in repo.files(root):
        if any(matches(pattern, rel) for pattern in exclude):
            continue
        text = repo.read_text(root / rel)
        if text is None:
            continue
        count = len(text.splitlines())
        if count > limit:
            found.append(baseline.Finding(rel, "lines", f"{count} lines > {limit}"))
    return found


def check(root: Path, args: list[str]) -> list[str]:
    """The lane's entry point."""
    parser = argparse.ArgumentParser(prog="dev check file-length")
    parser.add_argument("--max", type=int, required=True)
    parser.add_argument("--exclude", default="")
    parsed = parser.parse_args(args)
    exclude = [p for p in parsed.exclude.split(",") if p]
    return baseline.check(findings(root, parsed.max, exclude), root / BASELINE)
