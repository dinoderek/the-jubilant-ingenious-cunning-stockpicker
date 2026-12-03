"""The `imports` lane: the layer rules and no import cycles.

It reads every import, at any depth and under `TYPE_CHECKING` too, in the
packages it is given (tests are not among them). The rules are in
`scripts/import-rules.tsv`; that file's header says how to read them.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass, field
from pathlib import Path

from devtools import baseline

RULES = "scripts/import-rules.tsv"
BASELINE = "scripts/baselines/imports.tsv"
COLUMNS = 3  # kind, name, members


@dataclass
class Rules:
    """The parsed registry: ordered layers, and forbidden pairs."""

    layers: list[tuple[str, list[str]]] = field(default_factory=list)
    forbids: list[tuple[str, list[str]]] = field(default_factory=list)


@dataclass(frozen=True)
class Module:
    """A first-party module: its dotted name, file, and whether it is a package."""

    name: str
    path: str
    package: bool


class RulesError(ValueError):
    """A malformed rules file."""


def under(module: str, prefix: str) -> bool:
    """Whether module is prefix or inside it."""
    return module == prefix or module.startswith(prefix + ".")


def load_rules(path: Path) -> Rules:
    """Parses `layer <name> <members>` and `forbid <importer> <targets>` rows."""
    rules = Rules()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != COLUMNS or fields[0] not in ("layer", "forbid"):
            raise RulesError(f"{path.name}:{number}: want `layer|forbid<TAB>name<TAB>a,b`")
        members = [m for m in fields[2].split(",") if m]
        target = rules.layers if fields[0] == "layer" else rules.forbids
        target.append((fields[1], members))
    return rules


def discover(root: Path, packages: list[str]) -> dict[str, Module]:
    """Every module in the given package directories, by dotted name."""
    found: dict[str, Module] = {}
    for package in packages:
        base = (root / package).parent
        for file in sorted((root / package).rglob("*.py")):
            parts = list(file.relative_to(base).with_suffix("").parts)
            is_package = parts[-1] == "__init__"
            if is_package:
                parts.pop()
            name = ".".join(parts)
            found[name] = Module(name, file.relative_to(root).as_posix(), is_package)
    return found


def resolve(name: str, modules: dict[str, Module]) -> str | None:
    """The longest first-party module that name is, or is inside."""
    parts = name.split(".")
    while parts:
        candidate = ".".join(parts)
        if candidate in modules:
            return candidate
        parts.pop()
    return None


def imports_of(module: Module, source: str, modules: dict[str, Module]) -> set[str]:
    """The first-party modules a module imports."""
    targets: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package = module.name.split(".")
                if not module.package:
                    package.pop()
                package = package[: len(package) - (node.level - 1)]
                base = ".".join([*package, base] if base else package)
            names = [f"{base}.{alias.name}" for alias in node.names] or [base]
        for name in names:
            resolved = resolve(name, modules)
            if resolved and resolved != module.name:
                targets.add(resolved)
    return targets


def layer_of(name: str, rules: Rules) -> tuple[int, str] | None:
    """The index and member of the layer row whose member is the longest match."""
    best: tuple[int, str] | None = None
    for index, (_, members) in enumerate(rules.layers):
        for member in members:
            if under(name, member) and (best is None or len(member) > len(best[1])):
                best = (index, member)
    return best


def edge_findings(
    importer: Module, target: str, rules: Rules, tops: set[str]
) -> list[baseline.Finding]:
    """What is wrong with one import edge."""
    found: list[baseline.Finding] = []
    for name, targets in rules.forbids:
        if under(importer.name, name) and any(under(target, t) for t in targets):
            found.append(
                baseline.Finding(importer.path, "forbid", f"{importer.name} imports {target}")
            )
    if importer.name.split(".")[0] not in tops:
        return found
    mine, theirs = layer_of(importer.name, rules), layer_of(target, rules)
    if mine is None:
        if importer.name in tops and target.partition(".")[0] in tops:
            found.append(
                baseline.Finding(importer.path, "layer", f"{importer.name} imports {target}")
            )
        return found
    if theirs is not None and theirs[0] > mine[0]:
        upper, lower = rules.layers[theirs[0]][0], rules.layers[mine[0]][0]
        found.append(
            baseline.Finding(
                importer.path,
                "layer",
                f"{importer.name} ({lower}) imports {target} ({upper}); layers run one way",
            )
        )
    return found


def cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected groups of more than one node (Tarjan), each sorted."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    groups: list[list[str]] = []

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            group: list[str] = []
            while True:
                top = stack.pop()
                on_stack.discard(top)
                group.append(top)
                if top == node:
                    break
            if len(group) > 1:
                groups.append(sorted(group))

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return sorted(groups)


def unmatched(rules: Rules, modules: dict[str, Module]) -> list[str]:
    """Rule names that match no module: a stale or misspelt row."""
    names = [m for _, members in rules.layers for m in members]
    names += [n for name, targets in rules.forbids for n in (name, *targets)]
    return [
        f"{RULES}: {n} matches no module"
        for n in dict.fromkeys(names)
        if not any(under(m, n) for m in modules)
    ]


def analyse(
    root: Path, packages: list[str], rules: Rules
) -> tuple[list[str], list[baseline.Finding]]:
    """Registry errors, and the import findings for the baseline."""
    modules = discover(root, packages)
    tops = {m.split(".")[0] for _, members in rules.layers for m in members}
    graph: dict[str, set[str]] = {}
    found: list[baseline.Finding] = []
    for module in modules.values():
        layered = module.name.partition(".")[0] in tops and module.name not in tops
        if layered and layer_of(module.name, rules) is None:
            found.append(baseline.Finding(module.path, "layer", f"{module.name} is in no layer"))
        targets = imports_of(module, (root / module.path).read_text(encoding="utf-8"), modules)
        graph[module.name] = targets
        for target in sorted(targets):
            found += edge_findings(module, target, rules, tops)
    for group in cycles(graph):
        first = modules[group[0]]
        found.append(baseline.Finding(first.path, "cycle", "module cycle: " + " -> ".join(group)))
    member_graph: dict[str, set[str]] = {}
    for name, targets in graph.items():
        source = layer_of(name, rules)
        for target in targets:
            sink = layer_of(target, rules)
            if source and sink and source[1] != sink[1]:
                member_graph.setdefault(source[1], set()).add(sink[1])
    for group in cycles(member_graph):
        path = modules[group[0]].path if group[0] in modules else RULES
        found.append(baseline.Finding(path, "cycle", "package cycle: " + " -> ".join(group)))
    return unmatched(rules, modules), found


def check(root: Path, args: list[str]) -> list[str]:
    """The lane's entry point."""
    parser = argparse.ArgumentParser(prog="dev check imports")
    parser.add_argument("--package", action="append", required=True)
    parsed = parser.parse_args(args)
    try:
        rules = load_rules(root / RULES)
    except RulesError as err:
        return [str(err)]
    errors, found = analyse(root, parsed.package, rules)
    return errors + baseline.check(found, root / BASELINE)
