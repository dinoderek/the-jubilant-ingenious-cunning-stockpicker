"""The `complexity` lane: per-function limits on every Python file.

Cognitive complexity follows SonarSource's definition: +1 for each `if`,
`elif`, `else`, ternary, loop, `except`, `match` and run of like boolean
operators, plus the current nesting level for the structures that nest
(`if`, ternary, loops, `except`, `match`). Lambdas raise the nesting of what
they hold. A nested function is measured on its own, not in its parent.

Nesting is the depth of control blocks (`if`, loops, `try`, `match`); an
`elif` chain stays at its `if`'s depth. Lines run from `def` to the last line
of the body. Parameters count every kind, except a method's `self` or `cls`.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path

from devtools import baseline, repo

BASELINE = "scripts/baselines/complexity.tsv"
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef
LOOPS = (ast.For, ast.AsyncFor, ast.While)
TRIES = (ast.Try, ast.TryStar)


@dataclass(frozen=True)
class Limits:
    """The per-function targets."""

    cognitive: int
    lines: int
    nesting: int
    params: int


@dataclass(frozen=True)
class Measure:
    """One function's metrics."""

    name: str
    line: int
    cognitive: int
    lines: int
    nesting: int
    params: int


class Cognitive:
    """Scores one function body."""

    def __init__(self) -> None:
        self.score = 0

    def body(self, statements: list[ast.stmt], nesting: int) -> None:
        for statement in statements:
            self.statement(statement, nesting)

    def statement(self, node: ast.stmt, nesting: int) -> None:
        if isinstance(node, ast.If):
            self.branch(node, nesting, is_elif=False)
        elif isinstance(node, LOOPS):
            self.score += 1 + nesting
            self.expressions(node, nesting, skip=("body", "orelse"))
            self.body(node.body, nesting + 1)
            if node.orelse:
                self.score += 1
                self.body(node.orelse, nesting + 1)
        elif isinstance(node, TRIES):
            self.body(node.body, nesting)
            for handler in node.handlers:
                self.score += 1 + nesting
                self.body(handler.body, nesting + 1)
            self.body(node.orelse, nesting)
            self.body(node.finalbody, nesting)
        elif isinstance(node, ast.Match):
            self.score += 1 + nesting
            self.expression(node.subject, nesting)
            for case in node.cases:
                self.body(case.body, nesting + 1)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            self.expressions(node, nesting, skip=("body",))
            self.body(node.body, nesting)
        elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.expressions(node, nesting, skip=())

    def branch(self, node: ast.If, nesting: int, *, is_elif: bool) -> None:
        self.score += 1 if is_elif else 1 + nesting
        self.expression(node.test, nesting)
        self.body(node.body, nesting + 1)
        chained = elif_of(node)
        if chained is not None:
            self.branch(chained, nesting, is_elif=True)
        elif node.orelse:
            self.score += 1
            self.body(node.orelse, nesting + 1)

    def expressions(self, node: ast.AST, nesting: int, skip: tuple[str, ...]) -> None:
        for field, value in ast.iter_fields(node):
            if field in skip:
                continue
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.expr):
                    self.expression(child, nesting)
                elif isinstance(child, ast.AST) and not isinstance(child, ast.stmt):
                    self.expressions(child, nesting, skip=())

    def expression(self, node: ast.expr, nesting: int) -> None:
        if isinstance(node, ast.BoolOp):
            self.score += 1
        elif isinstance(node, ast.IfExp):
            self.score += 1 + nesting
            for part in (node.test, node.body, node.orelse):
                self.expression(part, nesting + 1)
            return
        elif isinstance(node, ast.Lambda):
            self.expression(node.body, nesting + 1)
            return
        self.expressions(node, nesting, skip=())


def elif_of(node: ast.If) -> ast.If | None:
    """The `elif` that continues an `if`, if any.

    An `elif` starts where its `if` does; an `if` inside `else:` is indented.
    """
    first = node.orelse[0] if len(node.orelse) == 1 else None
    if isinstance(first, ast.If) and first.col_offset == node.col_offset:
        return first
    return None


def depth(statements: list[ast.stmt]) -> int:
    """The deepest nesting of control blocks among the statements."""
    deepest = 0
    for node in statements:
        if isinstance(node, ast.If):
            inner, rest = depth(node.body), depth(node.orelse)
            # An elif chain stays at its if's depth; an else body nests one deeper.
            deepest = max(deepest, 1 + inner, rest if elif_of(node) else 1 + rest)
        elif isinstance(node, (*LOOPS, *TRIES, ast.Match)):
            deepest = max(deepest, 1 + max((depth(b) for b in blocks(node)), default=0))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            deepest = max(deepest, depth(node.body))
    return deepest


def blocks(node: ast.stmt) -> list[list[ast.stmt]]:
    """The statement lists a loop, try or match holds."""
    if isinstance(node, ast.Match):
        return [case.body for case in node.cases]
    if isinstance(node, TRIES):
        return [node.body, node.orelse, node.finalbody, *(h.body for h in node.handlers)]
    if isinstance(node, LOOPS):
        return [node.body, node.orelse]
    return []


def params(node: FunctionNode, in_class: bool) -> int:
    """The parameter count, without a method's self or cls."""
    arguments = node.args
    named = [*arguments.posonlyargs, *arguments.args]
    count = len(named) + len(arguments.kwonlyargs)
    count += (arguments.vararg is not None) + (arguments.kwarg is not None)
    if in_class and named and named[0].arg in ("self", "cls"):
        count -= 1
    return count


def measure(source: str) -> list[Measure]:
    """Every function's metrics, nested functions included."""
    found: list[Measure] = []

    def visit(node: ast.AST, scope: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scorer = Cognitive()
                scorer.body(child.body, 0)
                lines = (child.end_lineno or child.lineno) - child.lineno + 1
                name = f"{scope}{child.name}"
                found.append(
                    Measure(
                        name,
                        child.lineno,
                        scorer.score,
                        lines,
                        depth(child.body),
                        params(child, in_class),
                    )
                )
                visit(child, f"{name}.", in_class=False)
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{scope}{child.name}.", in_class=True)
            else:
                visit(child, scope, in_class)

    visit(ast.parse(source), "", in_class=False)
    return found


def findings(path: str, source: str, limits: Limits) -> list[baseline.Finding]:
    """The functions in one file that break a limit."""
    found: list[baseline.Finding] = []
    for m in measure(source):
        where = f"{m.name} (line {m.line})"
        for rule, value, limit in (
            ("cognitive", m.cognitive, limits.cognitive),
            ("lines", m.lines, limits.lines),
            ("nesting", m.nesting, limits.nesting),
            ("params", m.params, limits.params),
        ):
            if value > limit:
                found.append(baseline.Finding(path, rule, f"{where}: {value} > {limit}"))
    return found


def check(root: Path, args: list[str]) -> list[str]:
    """The lane's entry point."""
    parser = argparse.ArgumentParser(prog="dev check complexity")
    for flag in ("--cognitive", "--lines", "--nesting", "--params"):
        parser.add_argument(flag, type=int, required=True)
    parsed = parser.parse_args(args)
    limits = Limits(parsed.cognitive, parsed.lines, parsed.nesting, parsed.params)
    found: list[baseline.Finding] = []
    errors: list[str] = []
    for rel in repo.files(root):
        if not rel.endswith(".py"):
            continue
        source = repo.read_text(root / rel) or ""
        try:
            found += findings(rel, source, limits)
        except SyntaxError as err:
            errors.append(f"{rel}: cannot parse: {err.msg} (line {err.lineno})")
    return errors + baseline.check(found, root / BASELINE)
