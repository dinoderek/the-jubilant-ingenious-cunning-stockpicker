"""A fake `claude` CLI: scripted sessions for the Claude picker's tests, with no network.

`install` puts a `claude` on `PATH` that runs this file. Each call plays the
next behaviour of its plan, and the last one again once the plan runs out:

    ok           writes valid orders.json (equal weights over the priced symbols,
                 within the cap) and notes.md, then a successful result
    invalid      writes an orders.json of the wrong shape, then a successful result
    reject       writes orders the broker refuses (one symbol over the cap)
    silent       writes nothing, then a successful result
    crash        prints to stderr and exits 3 with no result
    hang         starts a grandchild that sleeps, records its PID, then sleeps
    usage-limit  reports the usage limit as the CLI does, and exits 1

Each call appends to `calls.jsonl` in its state directory what it saw: its
argv, its working directory's files, `notes.md`, `CLAUDE.md`, the files of
`research/` and each symbol's price in `prices/summary.csv`. Every behaviour
first emits the CLI's `system` init event, listing the tools named by
`--tools` and the model it reports: `model` if set, else the exact ID the
real CLI reports for `--model` (`ALIASES`), else `--model` itself. A new
behaviour is a function in `BEHAVIOURS`.

A call with no tools is the cutoff guard's question: it answers `claim`,
then appends its model to `claims.jsonl`.

A call whose tools include `WebSearch` is a researcher session instead. It
plays its subject's own plan (`research`: `SUBJECT=behaviour,behaviour;…`, the
subject read from the template's title, `market` for the overview), and
`dossier` for a subject with none, then appends to `research.jsonl`:

    dossier      writes dossier.md filling the prompt's template
    bad          writes a dossier.md missing the template's headings
    binary       writes a dossier.md that is not UTF-8
    linked       writes a good dossier, but dossier.md is a symlink to it
    crash, hang, usage-limit   as above

With `gather` set, each researcher first waits, up to `GATHER_WAIT` seconds,
until that many researchers have started, and records the most it saw
running at once.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest

PLAN = "FAKE_CLAUDE_PLAN"
STATE = "FAKE_CLAUDE_STATE"
USAGE = {
    "input_tokens": 120,
    "output_tokens": 30,
    "cache_creation_input_tokens": 400,
    "cache_read_input_tokens": 900,
}
RESEARCH = "FAKE_CLAUDE_RESEARCH"
MODEL = "FAKE_CLAUDE_MODEL"
CLAIM = "FAKE_CLAUDE_CLAIM"
CLAIMS = "claims.jsonl"
# What the real CLI reports for each alias the configs and the live lane name.
ALIASES = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
GATHER = "FAKE_CLAUDE_GATHER"
GATHER_WAIT = 10.0
GRANDCHILD = "grandchild.pid"
CALLS = "calls.jsonl"
RESEARCH_CALLS = "research.jsonl"
RUNNING = "running"
STARTED = "started"


def emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def result(is_error: bool = False, **extra: Any) -> dict[str, Any]:
    subtype = "error" if is_error else "success"
    return {"type": "result", "subtype": subtype, "is_error": is_error, "usage": USAGE, **extra}


def assistant(text: str, **extra: Any) -> dict[str, Any]:
    message = {"id": "msg_fake", "role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": {**message, "usage": USAGE}, **extra}


def finish(text: str) -> int:
    emit(assistant(text))
    emit(result(result=text))
    return 0


def ok() -> int:
    briefing = json.loads(Path("briefing.json").read_text(encoding="utf-8"))
    cap = Decimal(briefing["constraints"]["max_position_weight"])
    summary = Path("prices/summary.csv").read_text(encoding="utf-8").splitlines()[1:]
    priced = [row.split(",")[0] for row in summary if row.split(",")[1]]
    weight = min(cap, Decimal(1) / max(len(priced), 1)).quantize(Decimal("0.0001"), ROUND_DOWN)
    orders = [{"symbol": s, "weight": str(weight), "reason": "fake: equal"} for s in priced]
    Path("orders.json").write_text(json.dumps({"orders": orders}), encoding="utf-8")
    Path("notes.md").write_text(f"fake notes at tick {briefing['tick']}\n", encoding="utf-8")
    return finish("wrote orders")


def invalid() -> int:
    bad = {"orders": [{"symbol": "AAPL", "weight": "lots"}]}
    Path("orders.json").write_text(json.dumps(bad), encoding="utf-8")
    return finish("wrote bad orders")


def reject() -> int:
    briefing = json.loads(Path("briefing.json").read_text(encoding="utf-8"))
    symbol = briefing["constraints"]["universe"][0]
    orders = [{"symbol": symbol, "weight": "0.99", "reason": "fake: all in"}]
    Path("orders.json").write_text(json.dumps({"orders": orders}), encoding="utf-8")
    return finish("wrote orders over the cap")


def silent() -> int:
    return finish("wrote nothing")


def crash() -> int:
    sys.stderr.write("fake claude: boom\n")
    return 3


def hang() -> int:
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    (Path(os.environ[STATE]) / GRANDCHILD).write_text(str(sleeper.pid), encoding="utf-8")
    time.sleep(600)
    return 0


def usage_limit() -> int:
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1796922000}
    emit({"type": "rate_limit_event", "rate_limit_info": info})
    emit(assistant("You've hit your limit", error="rate_limit"))
    emit(result(is_error=True, api_error_status=429, result="You've hit your limit"))
    return 1


def template(argv: list[str]) -> list[str]:
    """The researcher prompt's template lines: from its title to the end."""
    lines = argv[argv.index("--print") + 1].splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("# "))
    return lines[start:]


def subject(argv: list[str]) -> str:
    title = template(argv)[0].removeprefix("# ")
    return "market" if title == "Market overview" else title


def dossier(argv: list[str]) -> int:
    filled = [
        line + ("\n\n- fake: a fact" if line.startswith("## ") else "") for line in template(argv)
    ]
    Path("dossier.md").write_text("\n".join(filled) + "\n", encoding="utf-8")
    return finish("wrote the dossier")


def bad(argv: list[str]) -> int:
    Path("dossier.md").write_text(template(argv)[0] + "\n\nNo sections.\n", encoding="utf-8")
    return finish("wrote a bad dossier")


def binary(_: list[str]) -> int:
    Path("dossier.md").write_bytes(b"\xff\xfe")
    return finish("wrote a dossier that is not UTF-8")


def linked(argv: list[str]) -> int:
    dossier(argv)
    Path("dossier.md").rename("elsewhere.md")
    Path("dossier.md").symlink_to(Path("elsewhere.md").resolve())
    return 0


RESEARCH_BEHAVIOURS: dict[str, Callable[[list[str]], int]] = {
    "dossier": dossier,
    "bad": bad,
    "binary": binary,
    "linked": linked,
    "crash": lambda _: crash(),
    "hang": lambda _: hang(),
    "usage-limit": lambda _: usage_limit(),
}


BEHAVIOURS: dict[str, Callable[[], int]] = {
    "ok": ok,
    "invalid": invalid,
    "reject": reject,
    "silent": silent,
    "crash": crash,
    "hang": hang,
    "usage-limit": usage_limit,
}


def _tools(argv: list[str]) -> list[str]:
    named = argv[argv.index("--tools") + 1] if "--tools" in argv else ""
    return named.split(",") if named else []


def reported(argv: list[str]) -> str:
    """The model ID the session reports."""
    asked = argv[argv.index("--model") + 1] if "--model" in argv else "default"
    return os.environ.get(MODEL) or ALIASES.get(asked, asked)


def init(argv: list[str]) -> None:
    emit(
        {
            "type": "system",
            "subtype": "init",
            "tools": _tools(argv),
            "mcp_servers": [],
            "model": reported(argv),
        }
    )


def claim(state: Path, argv: list[str]) -> int:
    with (state / CLAIMS).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps({"model": reported(argv)}) + "\n")
    init(argv)
    return finish(os.environ[CLAIM])


def _seen(argv: list[str]) -> dict[str, Any]:
    here = Path.cwd()
    files = sorted(str(p.relative_to(here)) + ("/" if p.is_dir() else "") for p in here.rglob("*"))
    texts = {name: (here / name).read_text(encoding="utf-8") for name in ("notes.md", "CLAUDE.md")}
    research = {p.name: p.read_text(encoding="utf-8") for p in (here / "research").glob("*")}
    summary = (here / "prices" / "summary.csv").read_text(encoding="utf-8").splitlines()[1:]
    prices = {row.split(",")[0]: row.split(",")[1] for row in summary}
    seen = {"files": files, "research": research, "prices": prices}
    return {"argv": argv, "cwd": str(here), **seen, **texts}


def _next(counter: Path, plan: list[str]) -> str:
    """The plan's next behaviour, counted in `counter`; the last once it runs out."""
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(count + 1), encoding="utf-8")
    return plan[min(count, len(plan) - 1)]


def research_plan(text: str, name: str) -> list[str]:
    plans = dict(entry.split("=", 1) for entry in text.split(";") if entry)
    return plans.get(name, "dossier").split(",")


def _gather(state: Path, wanted: int) -> int:
    """Waits until `wanted` researchers have started, or `GATHER_WAIT` passes; the most
    seen running at once meanwhile."""
    started, running = state / STARTED, state / RUNNING
    most = len(list(running.iterdir()))
    deadline = time.monotonic() + GATHER_WAIT
    while len(list(started.iterdir())) < wanted and time.monotonic() < deadline:
        time.sleep(0.01)
        most = max(most, len(list(running.iterdir())))
    return max(most, len(list(running.iterdir())))


def research(state: Path, argv: list[str]) -> int:
    name = subject(argv)
    behaviour = _next(state / f"research-{name}.count", research_plan(os.environ[RESEARCH], name))
    marker = state / RUNNING / str(os.getpid())
    for directory in (state / RUNNING, state / STARTED):
        directory.mkdir(exist_ok=True)
        (directory / marker.name).touch()
    try:
        wanted = int(os.environ[GATHER])
        most = _gather(state, wanted) if wanted else 0
        call = {"subject": name, "behaviour": behaviour, "running": most, "argv": argv}
        with (state / RESEARCH_CALLS).open("a", encoding="utf-8") as calls:
            calls.write(json.dumps(call) + "\n")
        init(argv)
        return RESEARCH_BEHAVIOURS[behaviour](argv)
    finally:
        marker.unlink()


def main(argv: list[str]) -> int:
    state = Path(os.environ[STATE])
    if not _tools(argv):
        return claim(state, argv)
    if "WebSearch" in _tools(argv):
        return research(state, argv)
    behaviour = _next(state / "count", os.environ[PLAN].split(","))
    with (state / CALLS).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps({"behaviour": behaviour, **_seen(argv)}) + "\n")
    init(argv)
    return BEHAVIOURS[behaviour]()


@dataclass(frozen=True)
class FakeClaude:
    """An installed fake: its state directory, and what its calls saw."""

    state: Path

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / CALLS
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def behaviours(self) -> list[str]:
        return [call["behaviour"] for call in self.calls()]

    def research_calls(self) -> list[dict[str, Any]]:
        path = self.state / RESEARCH_CALLS
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def researched(self) -> list[tuple[str, str]]:
        """Each researcher call's subject and behaviour, sorted (they run in parallel)."""
        return sorted((call["subject"], call["behaviour"]) for call in self.research_calls())

    def claims(self) -> list[str]:
        """The model each cutoff question asked."""
        path = self.state / CLAIMS
        if not path.exists():
            return []
        return [json.loads(line)["model"] for line in path.read_text(encoding="utf-8").splitlines()]

    def grandchild(self) -> int:
        return int((self.state / GRANDCHILD).read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Settings:
    """How every installed fake session behaves: `gather` (module docstring), the model ID
    it reports (`model`; empty for the real CLI's), and its answer to the cutoff question."""

    gather: int = 0
    model: str = ""
    claim: str = "2026-06"


def install(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: str,
    research: str = "",
    settings: Settings = Settings(),
) -> FakeClaude:
    """Puts a fake `claude` first on `PATH`, playing `plan` (comma-separated behaviours)
    for picker sessions and `research` for researcher sessions, with `settings`."""
    for behaviour in plan.split(","):
        assert behaviour in BEHAVIOURS, behaviour
    for entry in filter(None, research.split(";")):
        for behaviour in entry.split("=", 1)[1].split(","):
            assert behaviour in RESEARCH_BEHAVIOURS, behaviour
    bin_dir, state = root / "fake-bin", root / "fake-state"
    bin_dir.mkdir()
    state.mkdir()
    script = bin_dir / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{__file__}" "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(PLAN, plan)
    monkeypatch.setenv(RESEARCH, research)
    monkeypatch.setenv(GATHER, str(settings.gather))
    monkeypatch.setenv(MODEL, settings.model)
    monkeypatch.setenv(CLAIM, settings.claim)
    monkeypatch.setenv(STATE, str(state))
    return FakeClaude(state)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
