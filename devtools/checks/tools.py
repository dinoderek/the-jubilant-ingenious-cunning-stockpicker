"""The `format`, `lint` and `types` lanes: ruff and strict mypy, with baselines.

Each takes `--config <pyproject>` (default: the root's) so a test can point
the repository's own settings at a fixture.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from pathlib import Path

from devtools import baseline, repo

LINT_BASELINE = "scripts/baselines/lint.tsv"
TYPES_BASELINE = "scripts/baselines/types.tsv"
# Comments a tool honours to skip a check: ruff's and flake8's (any `ruff:`
# directive, including disable and enable ranges), mypy's (any inline
# `mypy:` config), coverage's (matched as loosely as coverage's own default
# pattern: optional colon, no word end, so "no coverage" counts), and the
# formatter's fmt, yapf and isort directives.
SUPPRESSION = re.compile(
    r"#\s*(noqa\b|type:\s*ignore\b|pragma[:\s]?\s*no\s*(cover|branch)|ruff:|flake8:\s*noqa\b"
    r"|mypy:|fmt:\s*(off|skip)\b|yapf:\s*disable\b|isort:\s*(skip|off|skip_file)\b)",
    re.IGNORECASE,
)
# Names that switch a check off, as a name or as any string: typing's opt-out
# of type checking, and pytest-socket's markers and fixture that let a test
# reach the network, or its module, whose functions lift the block. Built from
# pieces so this file does not count itself.
OPT_OUTS = frozenset(
    "_".join(parts)
    for parts in (
        ("no", "type", "check"),
        ("no", "type", "check", "decorator"),
        ("enable", "socket"),
        ("socket", "enabled"),
        ("allow", "hosts"),
        ("pytest", "socket"),
    )
)
# Coverage applies its pragma to raw lines, so a pragma inside a string counts too.
COVERAGE_PRAGMA = re.compile(r"#\s*pragma[:\s]?\s*no\s*(cover|branch)", re.IGNORECASE)


def options(prog: str, root: Path, args: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=f"dev check {prog}")
    parser.add_argument("--config", type=Path, default=root / "pyproject.toml")
    parser.add_argument("paths", nargs="*")
    return parser.parse_args(args)


def tool(name: str, *args: str) -> list[str]:
    """argv for a dev tool installed in this environment."""
    return [sys.executable, "-m", name, *args]


def relative(root: Path, filename: str) -> str:
    path = Path(filename)
    path = path if path.is_absolute() else root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return filename


def format_check(root: Path, args: list[str]) -> list[str]:
    """Files ruff's formatter would change."""
    opts = options("format", root, args)
    argv = tool(
        "ruff", "format", "--check", "--output-format", "json", "--config", str(opts.config)
    )
    done = repo.run([*argv, *(opts.paths or ["."])], root)
    if done.code == 0:
        return []
    try:
        report = json.loads(done.output)
    except json.JSONDecodeError:
        return [f"ruff format failed (exit {done.code}):", *done.output.splitlines()]
    names = sorted({relative(root, item["filename"]) for item in report})
    return [f"{name}: not formatted; run uv run ruff format" for name in names] or [
        f"ruff format failed (exit {done.code})"
    ]


def suppressions(path: str, source: str) -> list[baseline.Finding]:
    """Inline suppressions and opt-outs: each needs a baseline row."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
        tree = ast.parse(source)
    except tokenize.TokenError, SyntaxError:
        return []
    hits = [
        (token.start[0], token.string.strip())
        for token in tokens
        if (token.type == tokenize.COMMENT and SUPPRESSION.search(token.string))
        or (token.type == tokenize.NAME and token.string in OPT_OUTS)
    ]
    hits += string_opt_outs(tree)
    seen = {line for line, _ in hits}
    hits += [
        (number, match.group(0))
        for number, text in enumerate(source.splitlines(), 1)
        if number not in seen and (match := COVERAGE_PRAGMA.search(text))
    ]
    return [
        baseline.Finding(path, "suppression", f"line {line}: {text}") for line, text in sorted(hits)
    ]


def string_opt_outs(tree: ast.AST) -> list[tuple[int, str]]:
    """Opt-outs named in a string, as in usefixtures(...) or add_marker(...)."""
    return [
        (node.lineno, repr(node.value))
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value in OPT_OUTS
    ]


def lint_check(root: Path, args: list[str]) -> list[str]:
    """Ruff findings and inline suppressions, against the lint baseline."""
    opts = options("lint", root, args)
    done = repo.run(
        tool(
            "ruff",
            "check",
            "--output-format",
            "json",
            "--config",
            str(opts.config),
            *(opts.paths or ["."]),
        ),
        root,
    )
    try:
        report = json.loads(done.output)
    except json.JSONDecodeError:
        return [f"ruff did not report (exit {done.code}):", *done.output.splitlines()]
    found = [
        baseline.Finding(
            relative(root, item["filename"]),
            item.get("code") or "syntax",
            f"line {item['location']['row']}: {item['message']}",
        )
        for item in report
    ]
    for rel in repo.files(root):
        if rel.endswith((".py", ".pyi")):
            found += suppressions(rel, repo.read_text(root / rel) or "")
    return baseline.check(found, root, LINT_BASELINE)


def types_check(root: Path, args: list[str]) -> list[str]:
    """Strict mypy errors, against the types baseline."""
    opts = options("types", root, args)
    done = repo.run(
        tool("mypy", "--config-file", str(opts.config), "--output", "json", *opts.paths), root
    )
    found: list[baseline.Finding] = []
    for line in done.output.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("severity") == "error":
            found.append(
                baseline.Finding(
                    relative(root, str(item["file"])),
                    str(item.get("code") or "error"),
                    f"line {item['line']}: {item['message']}",
                )
            )
    if done.code != 0 and not found:
        return [f"mypy failed (exit {done.code}):", *done.output.splitlines()]
    return baseline.check(found, root, TYPES_BASELINE)
