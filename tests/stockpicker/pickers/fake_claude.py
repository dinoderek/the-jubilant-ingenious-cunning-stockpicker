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
argv, its working directory's files, `notes.md` and `CLAUDE.md`. Every
behaviour first emits the CLI's `system` init event, listing the tools named by
`--tools`. A new behaviour is a function in `BEHAVIOURS`.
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
GRANDCHILD = "grandchild.pid"
CALLS = "calls.jsonl"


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
    return argv[argv.index("--tools") + 1].split(",") if "--tools" in argv else []


def _seen(argv: list[str]) -> dict[str, Any]:
    here = Path.cwd()
    files = sorted(str(p.relative_to(here)) + ("/" if p.is_dir() else "") for p in here.rglob("*"))
    texts = {name: (here / name).read_text(encoding="utf-8") for name in ("notes.md", "CLAUDE.md")}
    return {"argv": argv, "cwd": str(here), "files": files, **texts}


def main(argv: list[str]) -> int:
    state = Path(os.environ[STATE])
    counter = state / "count"
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(count + 1), encoding="utf-8")
    plan = os.environ[PLAN].split(",")
    behaviour = plan[min(count, len(plan) - 1)]
    with (state / CALLS).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps({"behaviour": behaviour, **_seen(argv)}) + "\n")
    emit({"type": "system", "subtype": "init", "tools": _tools(argv), "mcp_servers": []})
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

    def grandchild(self) -> int:
        return int((self.state / GRANDCHILD).read_text(encoding="utf-8"))


def install(root: Path, monkeypatch: pytest.MonkeyPatch, plan: str) -> FakeClaude:
    """Puts a fake `claude` first on `PATH`, playing `plan` (comma-separated behaviours)."""
    for behaviour in plan.split(","):
        assert behaviour in BEHAVIOURS, behaviour
    bin_dir, state = root / "fake-bin", root / "fake-state"
    bin_dir.mkdir()
    state.mkdir()
    script = bin_dir / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{__file__}" "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(PLAN, plan)
    monkeypatch.setenv(STATE, str(state))
    return FakeClaude(state)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
