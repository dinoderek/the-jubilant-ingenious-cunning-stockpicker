"""A fake `claude` CLI: scripted sessions for the Claude picker's tests, with no network.

`install` (`tests.stockpicker.pickers.fake_claude_install`) puts a `claude` on `PATH`
that runs this file. Each call plays the next behaviour of its plan, and the last
one again once the plan runs out:

    ok           writes valid orders.json (equal weights over the priced symbols,
                 within the cap) and notes.md, then a successful result
    invalid      writes an orders.json of the wrong shape, then a successful result
    reject       writes orders the broker refuses (one symbol over the cap)
    silent       writes nothing, then a successful result
    crash        prints to stderr and exits 3 with no result
    hang         starts a grandchild that sleeps, records its PID, then sleeps
    usage-limit  reports the usage limit as the CLI does, and exits 1

Each call appends to `calls.jsonl` in its state directory what it saw: its
argv, its working directory's files, `notes.md`, `CLAUDE.md`, `briefing.json`, the files of
`research/` and each symbol's price in `prices/summary.csv`. Every behaviour
first emits the CLI's `system` init event, listing the tools named by
`--tools` and the model it reports: `model` if set, else the exact ID the
real CLI reports for `--model` (`ALIASES`), else `--model` itself. A new
behaviour is a function in `BEHAVIOURS`.

A call with no tools is the cutoff guard's question: it answers `claim`,
then appends its model to `claims.jsonl`.

A call whose tools include `WebSearch` is a researcher session instead. It
plays its subject's own plan (`research`: `SUBJECT=behaviour,behaviour;…`, the
subject read from the template's title, such as `Market feed` or `AAPL ticker
feed`), and `product` for a subject with none, then appends to
`research.jsonl`. Each writes the file the prompt names. One that fills a template
first makes `SEARCHES` web searches and fetches each page it cites (`FETCHES` with
one item per section), as the CLI reports them, each fetch's result `PAGE`:

    product      fills a research product's template: one item per section citing
                 a news page dated the day before the cutoff; a ticker feed's flag no
    flagged      as product, with the ticker feed's flag yes
    pair         as product, two items per section
    mixed        as pair, plus four items per section the mechanical check drops:
                 no source, undated, dated after the cutoff, a disallowed kind
    mostly-dropped  as product, plus those four dropped items per section
    stale        as product, every source dated `STALE` before the cutoff
    older        as product, every source dated two days before the cutoff
    unfetched    as pair, but its first fetch fails, its second names a `www.` form
    bad          writes the template's title and no sections
    binary       writes a file that is not UTF-8
    linked       writes a good product, but the file is a symlink to it
    turn-limit   makes one web search, then reports the turn limit as the CLI
                 does, writing nothing, and exits 1
    crash, hang, usage-limit   as above

A call whose tools include `WebFetch` but not `WebSearch` is a reviewer session. It
plays its product's own plan (`review`, in the same form, the product read from the
prompt's `Product:` line, such as `AAPL ticker feed`; default `keep`), takes each
item listed as verified so, judges each other on its record, or by a web fetch if it
has none, writes `review.json`, then appends to `review.jsonl`:

    keep         keeps every item
    drop-first   drops item 1, as hindsight wording
    unconfirmed  drops item 1, its source unconfirmed by a fetch
    drop-all     drops every item
    partial      judges item 1 only
    on-record    keeps every item, claiming it was checked on its record
    bad          writes text that is not JSON
    crash, hang, usage-limit   as above

With `gather` set, each researcher first waits, up to `GATHER_WAIT` seconds,
until that many researchers have started, and records the most it saw
running at once.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

PLAN = "FAKE_CLAUDE_PLAN"
STATE = "FAKE_CLAUDE_STATE"
USAGE = {
    "input_tokens": 120,
    "output_tokens": 30,
    "cache_creation_input_tokens": 400,
    "cache_read_input_tokens": 900,
}
RESEARCH = "FAKE_CLAUDE_RESEARCH"
REVIEW = "FAKE_CLAUDE_REVIEW"
MODEL = "FAKE_CLAUDE_MODEL"
CLAIM = "FAKE_CLAUDE_CLAIM"
CLAIMS = "claims.jsonl"
# What the real CLI reports for each alias the configs and the live lane name.
ALIASES = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
GATHER = "FAKE_CLAUDE_GATHER"
ASSEMBLED = "Assembled for "
FLAG_HEADING = "## Company file update"
STALE = 500
SEARCHES, FETCHES = 2, 1
PAGE = "fake: published {day} by Example News, a news page."
HINDSIGHT, UNDATED = "fake: hindsight wording", "fake: the page shows no date"
GATHER_WAIT = 10.0
GRANDCHILD = "grandchild.pid"
CALLS = "calls.jsonl"
RESEARCH_CALLS = "research.jsonl"
REVIEW_CALLS = "review.jsonl"
PRODUCT_LINE = "Product: "
ITEMS_LINE = "Items:"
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


def use(name: str, given: dict[str, Any], content: str = "", error: bool = False) -> None:
    """Reports one tool call and its result, as the CLI does."""
    key = f"toolu_fake_{name}_{time.monotonic_ns()}"
    call = {"type": "tool_use", "id": key, "name": name, "input": given}
    emit({"type": "assistant", "message": {"id": f"msg_{key}", "content": [call]}})
    answer = {"type": "tool_result", "tool_use_id": key, "content": content, "is_error": error}
    emit({"type": "user", "message": {"role": "user", "content": [answer]}})


def searched(searches: int) -> None:
    for n in range(searches):
        use("WebSearch", {"query": f"fake query {n}"}, "fake: links")


def fetched(url: str, content: str, error: bool = False) -> None:
    use("WebFetch", {"url": url, "prompt": "fake: the date"}, content, error)


def ok() -> int:
    briefing = json.loads(Path("briefing.json").read_text(encoding="utf-8"))
    cap = Decimal(briefing["constraints"]["max_position_weight"])
    summary = Path("prices/summary.csv").read_text(encoding="utf-8").splitlines()[1:]
    tradable = set(briefing["constraints"]["universe"])
    priced = [
        row.split(",")[0] for row in summary if row.split(",")[1] and row.split(",")[0] in tradable
    ]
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


def turn_limit() -> int:
    searched(1)
    emit(result(is_error=True, subtype="error_max_turns", num_turns=2))
    return 1


def template(argv: list[str]) -> list[str]:
    """The researcher prompt's template lines: from its title to the end."""
    lines = argv[argv.index("--print") + 1].splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("# "))
    return lines[start:]


def subject(argv: list[str]) -> str:
    return template(argv)[0].removeprefix("# ")


def output(argv: list[str]) -> Path:
    """The file the prompt asks for."""
    return Path(re.findall(r"the file\s+`([^`]+)`", argv[argv.index("--print") + 1])[0])


def cutoff(argv: list[str]) -> datetime:
    """A research product's cutoff, from its template's `Assembled for` line."""
    line = next(line for line in template(argv) if line.startswith(ASSEMBLED))
    return datetime.fromisoformat(line.removeprefix(ASSEMBLED).rstrip(".").strip())


def fill(
    argv: list[str],
    flag: str = "Update: no.",
    items: tuple[int, int] = (1, 0),
    age: int = 1,
    fetch: Callable[[str, str], None] = fetched,
) -> int:
    """Writes a research product: per item section `good` cited items, each fetched with
    `fetch` first, and `extra` the mechanical check drops (`items` is `(good, extra)`);
    sources dated `age` days before the cutoff."""
    searched(SEARCHES)
    at, (good, extra) = cutoff(argv), items
    day, later = (at - timedelta(days=age)).date(), (at + timedelta(days=1)).date()
    nth = [f"{n + 1}" if n else "" for n in range(good)]
    for k in nth:
        fetch(f"https://example.com/fact{k}", PAGE.format(day=day))
    dropped = [
        "- fake: no source",
        "- fake: undated [source: news https://example.com/undated]",
        f"- fake: later [source: news {later} https://example.com/later]",
        f"- fake: a blog [source: blog {day} https://example.com/blog]",
    ][:extra]
    lines: list[str] = []
    for line in template(argv):
        lines.append(flag if line == "Update: no." else line)
        if line.startswith("## ") and line != FLAG_HEADING:
            facts = [f"- fake: a fact{' ' + k if k else ''} " for k in nth]
            kept = [
                f"{t}[source: news {day} https://example.com/fact{k}]"
                for t, k in zip(facts, nth, strict=True)
            ]
            lines += ["", *kept, *dropped]
    output(argv).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return finish("wrote the product")


def unfetched(url: str, page: str) -> None:
    """The first page's fetch fails; the second's names its URL differently."""
    first = url.endswith("/fact")
    fetched(url if first else url.replace("://", "://www.") + "/", "404" if first else page, first)


def bad(argv: list[str]) -> int:
    output(argv).write_text(template(argv)[0] + "\n\nNo sections.\n", encoding="utf-8")
    return finish("wrote a bad file")


def binary(argv: list[str]) -> int:
    output(argv).write_bytes(b"\xff\xfe")
    return finish("wrote a file that is not UTF-8")


def linked(argv: list[str]) -> int:
    fill(argv)
    output(argv).rename("elsewhere.md")
    output(argv).symlink_to(Path("elsewhere.md").resolve())
    return 0


def review_items(argv: list[str]) -> list[dict[str, Any]]:
    """The items listed in a reviewer prompt, after its `Items:` line."""
    text = argv[argv.index("--print") + 1]
    items: list[dict[str, Any]] = json.loads(text.split(f"\n{ITEMS_LINE}\n", 1)[1])
    return items


def review_subject(argv: list[str]) -> str:
    """The product a reviewer prompt names, such as `AAPL ticker feed`."""
    text = argv[argv.index("--print") + 1]
    return next(
        line.removeprefix(PRODUCT_LINE)
        for line in text.splitlines()
        if line.startswith(PRODUCT_LINE)
    )


def judge(
    argv: list[str], dropping: Callable[[int], str], only: int | None = None, claimed: bool = False
) -> int:
    """Writes `review.json`: each item taken as verified if it was given so, else judged
    on its record if it has one or `claimed`, else by a fetch; dropped for the reason
    `dropping` gives, if any (`UNDATED`: its source unconfirmed unless verified)."""
    rows = []
    for item in review_items(argv)[:only]:
        reason, verified = dropping(item["id"]), item["verified"] is not None
        confirmed = verified or reason != UNDATED
        on_record = claimed or (item["record"] is not None and confirmed)
        if not on_record and not verified:
            fetched(item["url"], "fake: the page")
        checked = "verified" if verified else "record" if on_record else "fetch"
        source = "confirmed" if confirmed else "unconfirmed"
        row = {"id": item["id"], "source": source, "checked": checked, "verdict": "keep"}
        rows.append({**row, "verdict": "drop", "reason": reason} if reason else row)
    output(argv).write_text(json.dumps({"items": rows}), encoding="utf-8")
    return finish("wrote the review")


def unreadable(argv: list[str]) -> int:
    output(argv).write_text("not json", encoding="utf-8")
    return finish("wrote a bad review")


REVIEW_BEHAVIOURS: dict[str, Callable[[list[str]], int]] = {
    "keep": lambda argv: judge(argv, lambda n: ""),
    "drop-first": lambda argv: judge(argv, lambda n: HINDSIGHT if n == 1 else ""),
    "unconfirmed": lambda argv: judge(argv, lambda n: UNDATED if n == 1 else ""),
    "drop-all": lambda argv: judge(argv, lambda n: HINDSIGHT),
    "partial": lambda argv: judge(argv, lambda n: "", only=1),
    "on-record": lambda argv: judge(argv, lambda n: "", claimed=True),
    "bad": unreadable,
    "crash": lambda _: crash(),
    "hang": lambda _: hang(),
    "usage-limit": lambda _: usage_limit(),
}


RESEARCH_BEHAVIOURS: dict[str, Callable[[list[str]], int]] = {
    "product": fill,
    "flagged": lambda argv: fill(argv, flag="Update: yes. fake: results are out."),
    "pair": lambda argv: fill(argv, items=(2, 0)),
    "mixed": lambda argv: fill(argv, items=(4, 4)),
    "mostly-dropped": lambda argv: fill(argv, items=(1, 4)),
    "stale": lambda argv: fill(argv, age=STALE),
    "older": lambda argv: fill(argv, age=2),
    "unfetched": lambda argv: fill(argv, items=(2, 0), fetch=unfetched),
    "bad": bad,
    "binary": binary,
    "linked": linked,
    "turn-limit": lambda _: turn_limit(),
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
    named = ("notes.md", "CLAUDE.md", "briefing.json")
    texts = {name: (here / name).read_text(encoding="utf-8") for name in named}
    research = {p.name: p.read_text(encoding="utf-8") for p in (here / "research").glob("*")}
    summary = (here / "prices" / "summary.csv").read_text(encoding="utf-8").splitlines()[1:]
    prices = {row.split(",")[0]: row.split(",")[1] for row in summary}
    served = {p.name: p.read_text(encoding="utf-8") for p in (here / "prices").glob("*")}
    seen = {"files": files, "research": research, "prices": prices, "price_files": served}
    return {"argv": argv, "cwd": str(here), **seen, **texts}


def _next(counter: Path, plan: list[str]) -> str:
    """The plan's next behaviour, counted in `counter`; the last once it runs out."""
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(count + 1), encoding="utf-8")
    return plan[min(count, len(plan) - 1)]


def research_plan(text: str, name: str, default: str) -> list[str]:
    plans = dict(entry.split("=", 1) for entry in text.split(";") if entry)
    return plans.get(name, default).split(",")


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
    plan = research_plan(os.environ[RESEARCH], name, "product")
    behaviour = _next(state / f"research-{name}.count", plan)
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


def review(state: Path, argv: list[str]) -> int:
    name = review_subject(argv)
    plan = research_plan(os.environ[REVIEW], name, "keep")
    behaviour = _next(state / f"review-{name}.count", plan)
    call = {"subject": name, "behaviour": behaviour, "items": len(review_items(argv)), "argv": argv}
    with (state / REVIEW_CALLS).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(call) + "\n")
    init(argv)
    return REVIEW_BEHAVIOURS[behaviour](argv)


def main(argv: list[str]) -> int:
    state = Path(os.environ[STATE])
    if not _tools(argv):
        return claim(state, argv)
    if "WebSearch" in _tools(argv):
        return research(state, argv)
    if "WebFetch" in _tools(argv):
        return review(state, argv)
    behaviour = _next(state / "count", os.environ[PLAN].split(","))
    with (state / CALLS).open("a", encoding="utf-8") as calls:
        calls.write(json.dumps({"behaviour": behaviour, **_seen(argv)}) + "\n")
    init(argv)
    return BEHAVIOURS[behaviour]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
