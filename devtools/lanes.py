"""The lane registry and the parallel lane runner behind `./dev test`."""

from __future__ import annotations

import fnmatch
import shlex
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from devtools import repo

REGISTRY = "scripts/lanes.tsv"
RESULTS = ".test-ai-results"
GATES = ("required", "extra")
COLUMNS = 4  # name, gate, triggers, command


@dataclass(frozen=True)
class Lane:
    """One registry row."""

    name: str
    gate: str
    triggers: tuple[str, ...]
    command: str


@dataclass(frozen=True)
class LaneResult:
    """How a lane ended."""

    lane: Lane
    code: int
    seconds: float
    log: str

    @property
    def passed(self) -> bool:
        return self.code == 0


class RegistryError(ValueError):
    """A malformed lane registry or an unknown lane."""


def load(path: Path) -> list[Lane]:
    """Parses the registry: tab-separated `name  gate  triggers  command`."""
    lanes: list[Lane] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != COLUMNS or fields[1] not in GATES or not fields[3].strip():
            raise RegistryError(
                f"{path.name}:{number}: want `name<TAB>required|extra<TAB>triggers<TAB>command`"
            )
        if any(lane.name == fields[0] for lane in lanes):
            raise RegistryError(f"{path.name}:{number}: lane {fields[0]} is listed twice")
        triggers = tuple(t for t in fields[2].split(",") if t)
        lanes.append(Lane(fields[0], fields[1], triggers, fields[3]))
    return lanes


def matches(pattern: str, path: str) -> bool:
    """Whether a trigger pattern matches a repo path.

    A pattern ending in / matches any path with that directory in it, one with
    a / matches the whole path, and any other matches the file name.
    """
    path = path.strip("/")
    if pattern.endswith("/"):
        directory = pattern.strip("/")
        return f"/{directory}/" in f"/{path}/" and path != directory
    if "/" in pattern:
        return fnmatch.fnmatch(path, pattern)
    return fnmatch.fnmatch(path.rsplit("/", 1)[-1], pattern)


def select(lanes: list[Lane], args: list[str]) -> list[Lane]:
    """The lanes `./dev test [lane... | for <path>...]` runs."""
    required = [lane for lane in lanes if lane.gate == "required"]
    if not args:
        return required
    if args[0] == "for":
        paths = args[1:]
        if not paths:
            raise RegistryError("`./dev test for` needs at least one path")
        if REGISTRY in (p.removeprefix("./").strip("/") for p in paths):
            return required
        return [
            lane for lane in required if any(matches(t, p) for t in lane.triggers for p in paths)
        ]
    known = {lane.name: lane for lane in lanes}
    unknown = [name for name in args if name not in known]
    if unknown:
        raise RegistryError(f"unknown lane: {', '.join(unknown)} (lanes: {', '.join(known)})")
    return [known[name] for name in dict.fromkeys(args)]


def argv(command: str) -> list[str]:
    """A registry command as argv: a leading `dev` or `python` runs on this Python."""
    words = shlex.split(command)
    if words[0] == "dev":
        return [sys.executable, "-m", "devtools", *words[1:]]
    if words[0] == "python":
        return [sys.executable, *words[1:]]
    return words


def run_lane(lane: Lane, root: Path, results: Path) -> LaneResult:
    """Runs one lane and writes its log."""
    start = time.monotonic()
    done = repo.run(argv(lane.command), cwd=root)
    seconds = time.monotonic() - start
    log = results / f"{lane.name}.log"
    log.write_text(f"$ {lane.command}\n{done.output}\nexit {done.code}\n", encoding="utf-8")
    return LaneResult(lane, done.code, seconds, log.relative_to(root).as_posix())


def summary(results: list[LaneResult], root: Path) -> str:
    """The Markdown summary: every lane's result, then each failure's log tail."""
    failed = [r for r in results if not r.passed]
    verdict = "FAIL" if failed else "PASS"
    lines = [
        "# Test summary",
        "",
        f"**{verdict}**: {len(results) - len(failed)} of {len(results)} lanes passed.",
        "",
        "| Lane | Gate | Result | Seconds | Log |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        result = "pass" if r.passed else f"FAIL (exit {r.code})"
        lines.append(f"| {r.lane.name} | {r.lane.gate} | {result} | {r.seconds:.1f} | {r.log} |")
    for r in failed:
        text = repo.read_text(root / r.log) or ""
        lines += ["", f"## {r.lane.name}", "", "```text", *text.splitlines()[-40:], "```"]
    return "\n".join(lines) + "\n"


def run_all(lanes: list[Lane], root: Path, out: TextIO) -> int:
    """Runs lanes in parallel with no fail-fast; non-zero when any lane fails."""
    results_dir = root / RESULTS
    results_dir.mkdir(exist_ok=True)
    if not lanes:
        out.write("no lane matches\n")
    finished: list[LaneResult] = []
    with ThreadPoolExecutor(max_workers=max(len(lanes), 1)) as pool:
        futures = [pool.submit(run_lane, lane, root, results_dir) for lane in lanes]
        for future in futures:
            result = future.result()
            finished.append(result)
            word = "pass" if result.passed else "FAIL"
            out.write(f"{word:4}  {result.lane.name} ({result.seconds:.1f}s)  {result.log}\n")
    (results_dir / "summary.md").write_text(summary(finished, root), encoding="utf-8")
    out.write(f"summary: {RESULTS}/summary.md\n")
    return 0 if all(r.passed for r in finished) else 1
