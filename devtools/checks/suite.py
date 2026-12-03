"""The `unit` and `coverage` lanes: the whole test suite, with no network; and the
live lanes: named live test files, with the network allowed.

All run pytest with the settings in `pyproject.toml`, whose `addopts` block
every socket but Unix ones (pytest-socket), so a test that reaches the
network fails. Only a live lane lifts the block, for the files it names: they
are named `live_<integration>.py`, so the suite's default collection, which
takes `test_*.py`, never runs them.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from devtools import repo

COVERAGE_JSON = ".test-ai-results/coverage.json"


def pytest(root: Path, config: Path, *args: str) -> repo.Result:
    """Runs pytest at root with the given pyproject's settings."""
    argv = [sys.executable, "-m", "pytest", "-c", str(config), "--rootdir", str(root), *args]
    return repo.run(argv, root)


def options(prog: str, root: Path, args: list[str], *, thresholds: bool) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=f"dev check {prog}")
    parser.add_argument("--config", type=Path, default=root / "pyproject.toml")
    if thresholds:
        parser.add_argument("--min-lines", type=float, required=True)
        parser.add_argument("--min-branches", type=float, required=True)
    parser.add_argument("paths", nargs="*")
    return parser.parse_args(args)


def unit_check(root: Path, args: list[str]) -> list[str]:
    """The suite passes."""
    opts = options("unit", root, args, thresholds=False)
    done = pytest(root, opts.config, "-q", *opts.paths)
    sys.stdout.write(done.output)
    return [] if done.code == 0 else [f"pytest failed (exit {done.code}); its output is above"]


def percent(covered: int, total: int) -> float:
    """Coverage as a percentage; nothing to cover counts as fully covered."""
    return 100.0 if total == 0 else 100.0 * covered / total


def threshold_errors(totals: dict[str, Any], min_lines: float, min_branches: float) -> list[str]:
    """Whether line and branch coverage each meet their minimum."""
    lines = percent(int(totals["covered_lines"]), int(totals["num_statements"]))
    branches = percent(int(totals["covered_branches"]), int(totals["num_branches"]))
    errors = []
    if lines < min_lines:
        errors.append(f"line coverage {lines:.1f}% is below {min_lines:g}%")
    if branches < min_branches:
        errors.append(f"branch coverage {branches:.1f}% is below {min_branches:g}%")
    return errors


def coverage_check(root: Path, args: list[str]) -> list[str]:
    """The suite passes and covers enough lines and branches."""
    opts = options("coverage", root, args, thresholds=True)
    report = root / COVERAGE_JSON
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    done = pytest(
        root,
        opts.config,
        "-q",
        "--cov",
        "--cov-branch",
        f"--cov-config={opts.config}",
        f"--cov-report=json:{report}",
        "--cov-report=term-missing:skip-covered",
        *opts.paths,
    )
    sys.stdout.write(done.output)
    if done.code != 0:
        return [f"pytest failed (exit {done.code}); its output is above"]
    totals = json.loads(report.read_text(encoding="utf-8"))["totals"]
    return threshold_errors(totals, opts.min_lines, opts.min_branches)


def live_check(root: Path, args: list[str]) -> list[str]:
    """The named live test files pass, with the network allowed."""
    opts = options("live", root, args, thresholds=False)
    if not opts.paths:
        return ["name the live test files to run"]
    done = pytest(root, opts.config, "-q", "--force-enable-socket", *opts.paths)
    sys.stdout.write(done.output)
    return [] if done.code == 0 else [f"pytest failed (exit {done.code}); its output is above"]
