"""The gate checks behind `./dev check <name>`, which the lane registry runs.

Each check takes the repository root and its arguments and returns its
errors; no errors is a pass.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from devtools.checks import complexity, docs, filelength, imports, suite, tools, versions

Check = Callable[[Path, list[str]], list[str]]

CHECKS: dict[str, Check] = {
    "format": tools.format_check,
    "lint": tools.lint_check,
    "types": tools.types_check,
    "unit": suite.unit_check,
    "coverage": suite.coverage_check,
    "live": suite.live_check,
    "complexity": complexity.check,
    "file-length": filelength.check,
    "imports": imports.check,
    "versions": versions.check,
    "docs": docs.check,
}
