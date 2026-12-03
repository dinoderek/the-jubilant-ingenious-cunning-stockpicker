"""The `docs-check` lane: the doc rules in `docs/quality-gates.md`.

Budgets and which Markdown counts as a doc come from `scripts/doc-budgets.tsv`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from devtools import lanes, repo

REGISTRY = "scripts/doc-budgets.tsv"
ENTRY = "AGENTS.md"
ENTRYPOINTS = (ENTRY, "README.md")
INDEX_HEADINGS = ("## Always load", "## Load on demand")
HEADER = re.compile(r"^> \*\*Owns:\*\* .+ \*\*Not here:\*\* .+")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
CODE_SPAN = re.compile(r"`([^`\n]+)`")
LANE_CITE = re.compile(r"\./dev test ([a-z][\w-]*)")
NOT_A_PATH = re.compile(r"[\s<>*$~{}:=@()\[\]|,;\"']")
TRACKER = (
    (re.compile(r"github\.com/[\w.-]+/[\w.-]+/(issues|pull)/\d+"), "an issue or PR URL"),
    # Not after a quote, so a hex colour such as "#333" is not one.
    (re.compile(r"(?<![\w&/#\"'])#\d+\b"), "an issue or PR number"),
)
# Engine plan and task IDs have at least three digits; t1 or p95 are words.
ITEM_ID = re.compile(r"(?<![\w-])[pt]\d{3,}\b")
SKIP_TRACKER = ("uv.lock",)
# Fields per registry row, by kind.
COLUMNS = {"budget": 3, "set": 4, "exempt": 2, "ephemeral": 2}


@dataclass
class Registry:
    """The parsed docs registry."""

    default: int = 0
    budgets: dict[str, int] = field(default_factory=dict)
    sets: dict[str, tuple[int, list[str]]] = field(default_factory=dict)
    exempt: list[str] = field(default_factory=list)
    ephemeral: list[str] = field(default_factory=list)


class RegistryError(ValueError):
    """A malformed docs registry."""


def load_registry(path: Path) -> Registry:
    """Parses budget, set, exempt and ephemeral rows."""
    registry = Registry()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        kind = fields[0]
        if kind == "budget" and len(fields) == COLUMNS[kind] and fields[2].isdigit():
            if fields[1] == "*":
                registry.default = int(fields[2])
            else:
                registry.budgets[fields[1]] = int(fields[2])
        elif kind == "set" and len(fields) == COLUMNS[kind] and fields[2].isdigit():
            registry.sets[fields[1]] = (int(fields[2]), [m for m in fields[3].split(",") if m])
        elif kind in ("exempt", "ephemeral") and len(fields) == COLUMNS[kind]:
            getattr(registry, kind).append(fields[1])
        else:
            raise RegistryError(f"{path.name}:{number}: unknown or malformed row")
    if registry.default <= 0:
        raise RegistryError(f"{path.name}: needs a default row, budget<TAB>*<TAB><words>")
    return registry


def words(text: str) -> int:
    return len(text.split())


def outside_fences(text: str) -> str:
    """The text with fenced code blocks blanked, keeping line numbers."""
    kept: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            kept.append("")
        else:
            kept.append("" if fenced else line)
    return "\n".join(kept)


def section(text: str, heading: str) -> str:
    """The body under a `## ` heading, up to the next one."""
    lines = text.splitlines()
    if heading not in lines:
        return ""
    body: list[str] = []
    for line in lines[lines.index(heading) + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


def cited(text: str) -> set[str]:
    """Paths a passage names in code spans or link targets."""
    spans = CODE_SPAN.findall(text) + [m.split("#")[0] for m in LINK.findall(text)]
    return {m.removeprefix("./").rstrip("/") for m in spans}


def header_errors(doc: str, text: str) -> list[str]:
    """One Owns / Not here line, opening the doc under its title."""
    lines = [line for line in text.splitlines() if line.strip()]
    owns = [line for line in lines if line.startswith("> **Owns:**")]
    body = lines[1:] if lines and lines[0].startswith("# ") else lines
    if len(owns) != 1 or not body or not HEADER.match(body[0]):
        return [f"{doc}: open with one `> **Owns:** … **Not here:** …` line under the title"]
    return []


def path_errors(doc: str, text: str, root: Path, ignored: list[str]) -> list[str]:
    """Relative links and code-span paths that do not resolve."""
    errors: list[str] = []
    base = (root / doc).parent
    for target in LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#")[0]
        if path and not (base / path).exists():
            errors.append(f"{doc}: link {target} does not resolve")
    for span in CODE_SPAN.findall(text):
        if NOT_A_PATH.search(span) or span.startswith(("-", "http")):
            continue
        if "/" not in span and not span.endswith(".md"):
            continue
        rel = span.removeprefix("./").rstrip("/")
        exists = (root / rel).exists() or (base / rel).exists() or repo.is_ignored(rel, ignored)
        if not exists:
            errors.append(f"{doc}: cites {span}, which does not exist")
    return errors


def tracker_errors(rel: str, text: str, ephemeral: list[str]) -> list[str]:
    """Tracker IDs and paths into an ephemeral directory."""
    errors = [
        f"{rel}: names {what} ({m.group(0)}); docs and code never cite the tracker"
        for pattern, what in TRACKER
        for m in pattern.finditer(text)
    ]
    if rel.endswith(".md") or rel.startswith(".github/"):
        errors += [
            f"{rel}: names a plan or task ID ({m.group(0)}); docs never cite plans"
            for m in ITEM_ID.finditer(text)
        ]
    for prefix in ephemeral:
        pattern = re.compile(rf"(?<![\w.-]){re.escape(prefix.rstrip('/'))}/[\w.-]+")
        errors += [
            f"{rel}: cites {m.group(0)}; {prefix} is ephemeral and never cited"
            for m in pattern.finditer(text)
        ]
    return errors


def budget_errors(docs: dict[str, str], registry: Registry, always: list[str]) -> list[str]:
    """Per-doc budgets, set budgets, and the always-load set's membership."""
    errors: list[str] = []
    for doc, text in docs.items():
        limit = registry.budgets.get(doc, registry.default)
        if words(text) > limit:
            errors.append(f"{doc}: {words(text)} words, over its budget of {limit}")
    errors += [
        f"{REGISTRY}: budget row for {d}, which is not a doc"
        for d in registry.budgets
        if d not in docs
    ]
    for name, (limit, members) in registry.sets.items():
        chosen = [
            d for d in docs if any(d == m or (m.endswith("/") and d.startswith(m)) for m in members)
        ]
        total = sum(words(docs[d]) for d in chosen)
        if total > limit:
            errors.append(f"set {name}: {total} words, over its budget of {limit}")
    if "always-load" not in registry.sets:
        errors.append(f"{REGISTRY}: needs an always-load set")
    elif sorted(registry.sets["always-load"][1]) != sorted([ENTRY, *always]):
        errors.append(f"{REGISTRY}: the always-load set must be {ENTRY} plus its Always load list")
    return errors


def index_errors(docs: dict[str, str], root: Path) -> tuple[list[str], list[str]]:
    """Every doc but the entrypoints is indexed; CLAUDE.md links to AGENTS.md."""
    entry = docs.get(ENTRY, "")
    always = sorted(d for d in cited(section(entry, INDEX_HEADINGS[0])) if d in docs)
    indexed = cited(section(entry, INDEX_HEADINGS[0]) + section(entry, INDEX_HEADINGS[1]))
    errors = [
        f"{doc}: not in {ENTRY}'s Always load or Load on demand"
        for doc in docs
        if doc not in ENTRYPOINTS and doc not in indexed
    ]
    claude = root / "CLAUDE.md"
    if not claude.is_symlink() or claude.readlink().as_posix() != ENTRY:
        errors.append(f"CLAUDE.md: must be a symlink to {ENTRY}")
    if ENTRY not in docs:
        errors.append(f"{ENTRY}: missing; it is the entrypoint")
    return errors, always


def under_any(rel: str, prefixes: list[str]) -> bool:
    return any(rel.startswith(p) for p in prefixes)


def check(root: Path, args: list[str]) -> list[str]:
    """The lane's entry point."""
    del args
    try:
        registry = load_registry(root / REGISTRY)
        lane_names = {lane.name for lane in lanes.load(root / lanes.REGISTRY)}
    except (RegistryError, lanes.RegistryError, OSError) as err:
        return [str(err)]
    ignored = repo.ignored_patterns(root)
    errors: list[str] = []
    docs: dict[str, str] = {}
    for rel in repo.files(root):
        if under_any(rel, registry.ephemeral) or rel in SKIP_TRACKER:
            continue
        text = repo.read_text(root / rel)
        if text is None or (root / rel).is_symlink():
            continue
        errors += tracker_errors(rel, text, registry.ephemeral)
        if rel.endswith(".md") and not under_any(rel, registry.exempt):
            docs[rel] = text
    index, always = index_errors(docs, root)
    errors += index + budget_errors(docs, registry, always)
    for doc, text in docs.items():
        prose = outside_fences(text)
        errors += header_errors(doc, text) + path_errors(doc, prose, root, ignored)
        errors += [
            f"{doc}: cites lane {m.group(1)}, which {lanes.REGISTRY} does not list"
            for m in LANE_CITE.finditer(prose)
            if m.group(1) != "for" and m.group(1) not in lane_names
        ]
    return errors
