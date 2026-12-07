"""The researcher: one lean Claude CLI session that writes one subject's dossier.

A researcher session uses the picker's lean launch (`stockpicker.pickers.session`)
with its own tools, `TOOLS`: web search, web fetch and file writing only, so
it can read the web but not run anything or read files. Its whole task is the
print prompt (`prompt`): research one subject as of now and write
`dossier.md` in a fresh, empty workspace, filling a fixed template
(`template`). A dossier must keep the template's title and every heading, in
order (`check`). `PROMPT_VERSION` versions the prompt and template; change it
with their text. The experiment's `[researcher]` pins the model, effort,
timeout and retries.

`attempts` is the session loop every researcher shares, the research
products' too (`stockpicker.research.collect`). `research` runs it for a
dossier: up to `1 + retries` times, until one session writes a dossier that
passes the check. A crash, a timeout or a bad dossier
is tried again; the usage limit stops at once and sets the shared `halted`
flag, so no further session starts. Every session passes the given guard; a
refused one stops the subject at once, with no dossier.
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from stockpicker.core.config import Agent
from stockpicker.core.timeutil import format_instant
from stockpicker.pickers.session import (
    Clock,
    Guard,
    Outcome,
    SessionResult,
    command,
    run_session,
)
from stockpicker.research.dossiers import MARKET, Researcher

PROMPT_VERSION = 1
TOOLS = ("WebSearch", "WebFetch", "Write")
OUTPUT = "dossier.md"
MISSING = f"{OUTPUT} is missing or not UTF-8 text"

SYMBOL_SECTIONS = (
    "Business",
    "Recent developments",
    "Results and guidance",
    "Valuation and market view",
    "Risks and catalysts",
    "Sources",
)
MARKET_TITLE = "Market overview"
MARKET_SECTIONS = (
    "Indices and breadth",
    "Rates, inflation and the economy",
    "Sectors and themes",
    "Events ahead",
    "Sources",
)

PROMPT = """\
You are the researcher for a stock-picking experiment. It is now {now}.
Research {what}, using web search and web fetch, then write the file
`{output}` in the current directory, filling the template below. Keep its
title and every `##` heading, in order, and under each heading write short,
factual bullet points with their dates. List each source's URL under
`## Sources`. Use only what was published before now. Give facts and
context, not a recommendation to buy or sell. Keep it under 700 words.
Write the file once, then stop.

Template:

{template}"""
SYMBOL_TASK = (
    "the company whose stock trades as {subject}: what it does, its latest news, results"
    " and guidance, how the market values it, and its risks and coming catalysts"
)
MARKET_TASK = (
    "the US stock market as a whole: index levels and breadth, rates, inflation and the"
    " economy, sector moves and themes, and the events ahead"
)


def researcher(agent: Agent) -> Researcher:
    """What writes dossiers for an experiment's `[researcher]`."""
    return Researcher(PROMPT_VERSION, agent.model, agent.effort)


def headings(subject: str) -> tuple[str, ...]:
    """The template's title and section headings, in order."""
    if subject == MARKET:
        return (f"# {MARKET_TITLE}", *(f"## {s}" for s in MARKET_SECTIONS))
    return (f"# {subject}", *(f"## {s}" for s in SYMBOL_SECTIONS))


def template(subject: str) -> str:
    """The dossier template a session fills for `subject`."""
    title, *sections = headings(subject)
    return "\n\n".join([title, *sections]) + "\n"


def prompt(subject: str, now: datetime) -> str:
    """The session's whole task: research `subject` as of `now` into the template."""
    what = MARKET_TASK if subject == MARKET else SYMBOL_TASK.format(subject=subject)
    return PROMPT.format(
        now=format_instant(now), what=what, output=OUTPUT, template=template(subject)
    )


def research_command(agent: Agent, subject: str, now: datetime) -> list[str]:
    """The researcher's lean launch for one subject."""
    return command(agent.model, agent.effort, prompt=prompt(subject, now), tools=TOOLS)


def check(text: str | None, subject: str) -> tuple[str, ...]:
    """The problems with a dossier's text: missing, or not keeping the template's title
    first and every heading in order."""
    if text is None or not text.strip():
        return (MISSING,)
    found = [line.rstrip() for line in text.splitlines() if line.startswith("#")]
    wanted = headings(subject)
    if not found or found[0] != wanted[0]:
        return (f"{OUTPUT} does not start with {wanted[0]!r}",)
    problems: list[str] = []
    position = 1
    for heading in wanted[1:]:
        try:
            position = found.index(heading, position) + 1
        except ValueError:
            problems.append(f"{OUTPUT} lacks the heading {heading!r}, in order")
    return tuple(problems)


@dataclass(frozen=True)
class Attempt:
    """One researcher session: what it did, the output it wrote if that passed the check,
    and the check's problems otherwise."""

    argv: Sequence[str]
    result: SessionResult
    output: str | None
    problems: tuple[str, ...]

    @property
    def dossier(self) -> str | None:
        """The dossier it wrote, if that passed the check."""
        return self.output


@dataclass(frozen=True)
class Launch:
    """A researcher session to start: its command, the file it writes, and its agent."""

    argv: Sequence[str]
    output: str
    agent: Agent


@dataclass(frozen=True)
class Job:
    """One subject to research as of `now`, by the experiment's researcher agent."""

    subject: str
    now: datetime
    agent: Agent


def research(
    job: Job, halted: threading.Event, guard: Guard, clock: Clock = time.monotonic
) -> list[Attempt]:
    """The subject's sessions, until one writes a dossier that passes the check, its
    retries run out, `guard` refuses one, or the usage limit halts every researcher."""
    launch = Launch(research_command(job.agent, job.subject, job.now), OUTPUT, job.agent)
    return attempts(launch, lambda text: check(text, job.subject), halted, guard, clock)


def attempts(
    launch: Launch,
    checker: Callable[[str | None], tuple[str, ...]],
    halted: threading.Event,
    guard: Guard,
    clock: Clock = time.monotonic,
) -> list[Attempt]:
    """A researcher's sessions, each in a fresh, empty workspace, until one writes an output
    `checker` finds no problem with, `1 + retries` have run, `guard` refuses one, or the
    usage limit halts every researcher (it sets `halted`)."""
    found: list[Attempt] = []
    for _ in range(1 + launch.agent.retries):
        if halted.is_set():
            break
        with tempfile.TemporaryDirectory(prefix="stockpicker-research-") as scratch:
            workspace = Path(scratch)
            result = run_session(launch.argv, workspace, launch.agent.timeout, guard, clock)
            text = _read(workspace / launch.output) if result.outcome is Outcome.OK else None
        problems = checker(text) if result.outcome is Outcome.OK else ()
        passed = result.outcome is Outcome.OK and not problems
        found.append(Attempt(launch.argv, result, text if passed else None, problems))
        if result.outcome is Outcome.USAGE_LIMIT:
            halted.set()
        if passed or result.outcome in (Outcome.USAGE_LIMIT, Outcome.REFUSED):
            break
    return found


def _read(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
