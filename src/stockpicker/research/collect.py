"""One tick's research products for a universe: the researcher sessions and their outputs.

`collect_products` runs at a resolved universe's instant, the tick's cutoff:

1. The market feed and each symbol's ticker feed, `concurrency` sessions at a
   time, over the window from the previous cutoff (`ResearchTick.since`).
2. Then each symbol's company file, if `stockpicker.research.bar.trigger`
   says so: it has none, its ticker feed flags it, or its current one is
   below the bar at the cutoff, judged with the symbol's earnings dates at
   or before it.

Every session is a fresh researcher session (`stockpicker.research.researcher`
`attempts`): web search, web fetch and file writing only, past the cutoff
guard at the cutoff, tried `1 + retries` times until it writes a product of
the right shape (`stockpicker.research.products.structure`). The
mechanical check (`stockpicker.research.citations.check`) then drops the
items without an allowed source dated by the cutoff, and each output is filed
with its drops (`stockpicker.research.outputs`) as soon as it and every
earlier job of its stage have finished, so the files' order never depends on
timing. An output already filed for the instant, window and settings is
reused, so a repeat runs no session and writes nothing.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Symbol
from stockpicker.data.earnings import earnings_as_of
from stockpicker.ledger.filed import record_transcript
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.session import Clock, Guard, Outcome, command
from stockpicker.research import bar
from stockpicker.research.citations import Checked, check, sections
from stockpicker.research.outputs import (
    FAILED,
    REFUSED,
    SAVED,
    Output,
    OutputKey,
    current_company_file,
    file_output,
    find_output,
)
from stockpicker.research.products import (
    COMPANY_PRODUCT,
    MARKET,
    MARKET_PRODUCT,
    PROMPT_VERSION,
    TICKER_PRODUCT,
    Product,
    prompt,
    read_flag,
    structure,
)
from stockpicker.research.researcher import TOOLS, Attempt, Launch, attempts
from stockpicker.universe.builder import ResolvedUniverse
from stockpicker.universe.definition import ResearchSettings


@dataclass(frozen=True)
class ResearchTick:
    """A tick to research: the resolved universe at its cutoff, the universe's research
    settings, and the previous cutoff, where the feeds' window starts."""

    universe: ResolvedUniverse
    settings: ResearchSettings
    since: datetime

    @property
    def cutoff(self) -> datetime:
        """The tick's cutoff: the resolved universe's instant."""
        return self.universe.instant


@dataclass(frozen=True)
class Products:
    """A tick's outputs: the market feed, each symbol's ticker feed, and each symbol's
    company file written at this tick. A product the usage limit stopped is absent."""

    market: Output | None
    tickers: Mapping[Symbol, Output]
    company_files: Mapping[Symbol, Output]


@dataclass(frozen=True)
class _Job:
    product: Product
    subject: str
    key: OutputKey
    trigger: str | None = None


@dataclass
class _Run:
    data: DataDir
    tick: ResearchTick
    guard: Guard
    clock: Clock
    halted: threading.Event = field(default_factory=threading.Event)


def collect_products(data: DataDir, tick: ResearchTick, clock: Clock = time.monotonic) -> Products:
    """Collects the tick's research products (module docstring)."""
    run = _Run(data, tick, CutoffGuard(data, tick.cutoff), clock)
    symbols = tick.universe.symbols
    feeds = [_job(tick, MARKET_PRODUCT, MARKET)] + [_job(tick, TICKER_PRODUCT, s) for s in symbols]
    filed = _stage(run, feeds)
    tickers = {s: filed[s] for s in symbols if s in filed}
    written = _stage(run, [_company_job(run, s, tickers.get(s)) for s in symbols])
    files = {s: written[s] for s in symbols if s in written}
    return Products(filed.get(MARKET), tickers, files)


def _job(tick: ResearchTick, product: Product, subject: str, trigger: str | None = None) -> _Job:
    agent = tick.settings.agents[product.name]
    settings = {
        "prompt_version": PROMPT_VERSION,
        "model": agent.model,
        "effort": agent.effort,
        "sources": list(tick.settings.sources),
    }
    key = OutputKey(
        tick.universe.universe, tick.cutoff, tick.since, product.name, subject, settings
    )
    return _Job(product, subject, key, trigger)


def _company_job(run: _Run, symbol: Symbol, feed: Output | None) -> _Job | None:
    """The symbol's company-file job: one filed at this tick already, to reuse, or one the
    trigger calls for; None to keep the current version."""
    tick = run.tick
    job = _job(tick, COMPANY_PRODUCT, symbol)
    if find_output(run.data, job.key) is not None:
        return job
    current = current_company_file(run.data, tick.universe.universe, symbol, tick.cutoff)
    earnings = earnings_as_of(run.data, symbol, tick.cutoff) or ()
    judged = None if current is None else bar.problems(current.instant, current.cited(), earnings)
    why = bar.trigger(judged, None if feed is None else feed.flag())
    return None if why is None else _job(tick, COMPANY_PRODUCT, symbol, why)


def _stage(run: _Run, jobs: Sequence[_Job | None]) -> dict[str, Output]:
    """Runs the jobs with no output yet, `concurrency` at a time, then files each job's
    output in order; returns every job's output by subject."""
    wanted = [job for job in jobs if job is not None]
    found = {job.subject: find_output(run.data, job.key) for job in wanted}
    todo = [job for job in wanted if found[job.subject] is None]
    with ThreadPoolExecutor(max_workers=run.tick.settings.concurrency) as pool:
        futures = [pool.submit(_sessions, run, job) for job in todo]
        for job, future in zip(todo, futures, strict=True):
            found[job.subject] = _file(run, job, future.result())
    return {subject: output for subject, output in found.items() if output is not None}


def _sessions(run: _Run, job: _Job) -> list[Attempt]:
    tick = run.tick
    agent = tick.settings.agents[job.product.name]
    task = prompt(job.product, job.subject, (tick.since, tick.cutoff), tick.settings.sources)
    launch = Launch(
        command(agent.model, agent.effort, prompt=task, tools=TOOLS), job.product.output, agent
    )

    def shape(text: str | None) -> tuple[str, ...]:
        return structure(job.product, job.subject, text)

    return attempts(launch, shape, run.halted, run.guard, run.clock)


def _file(run: _Run, job: _Job, done: Sequence[Attempt]) -> Output | None:
    """Files the job's transcripts and its output; None when the usage limit stopped it,
    or cut its retries short, or it never started, so nothing is filed for it."""
    sessions = [_transcript(run, job, number, a) for number, a in enumerate(done, start=1)]
    if _halted(run, job, done):
        return None
    last = done[-1]
    record: dict[str, Any] = {
        "universe_id": run.tick.universe.id,
        "outcome": SAVED,
        "error": None,
        "text": last.output,
        "sections": [],
        "drops": [],
        "flag": None,
        "trigger": job.trigger,
        "bar": None,
        "sessions": sessions,
    }
    if last.output is None:
        refused = last.result.outcome is Outcome.REFUSED
        record["outcome"] = REFUSED if refused else FAILED
        record["error"] = _error(last)
    else:
        record.update(_checked(run, job, last.output))
    return file_output(run.data, job.key, record)


def _halted(run: _Run, job: _Job, done: Sequence[Attempt]) -> bool:
    """Whether the usage limit stopped the job before it was done: before its first
    session, in its last one, or before a retry it had left."""
    if not done:
        return True
    last = done[-1]
    if last.result.outcome is Outcome.USAGE_LIMIT:
        return True
    final = last.output is not None or last.result.outcome is Outcome.REFUSED
    retries = run.tick.settings.agents[job.product.name].retries
    return run.halted.is_set() and not final and len(done) < 1 + retries


def _checked(run: _Run, job: _Job, text: str) -> dict[str, Any]:
    """The mechanical check's verdict on a written product, and a company file's bar or a
    ticker feed's flag."""
    tick = run.tick
    found = sections(text)
    checked: Checked = check(found, job.product.sections, tick.settings.sources, tick.cutoff)
    extra: dict[str, Any] = {
        "sections": checked.sections_data(),
        "drops": [drop.to_data() for drop in checked.drops],
    }
    if job.product is TICKER_PRODUCT:
        flag = read_flag(found)
        extra["flag"] = None if isinstance(flag, str) else flag.to_data()
    if job.product is COMPANY_PRODUCT:
        cited = {heading: tuple(k.source for k in items) for heading, items in checked.kept}
        earnings = earnings_as_of(run.data, Symbol(job.subject), tick.cutoff) or ()
        extra["bar"] = list(bar.problems(tick.cutoff, cited, earnings))
    return extra


def _transcript(run: _Run, job: _Job, number: int, attempt: Attempt) -> dict[str, Any]:
    result = attempt.result
    summary = {
        "model": result.model,
        "outcome": result.outcome.value,
        "exit": result.exit,
        "duration_ms": result.duration_ms,
        "tokens": result.tokens.to_data(),
        "problems": list(attempt.problems),
    }
    record = {
        "universe": run.tick.universe.universe,
        "product": job.product.name,
        "subject": job.subject,
        "session": number,
        "purpose": "research",
        "argv": list(attempt.argv),
        **summary,
        "refusal": result.refusal,
        "events": result.events,
        "stderr": result.stderr,
    }
    return {**summary, "transcript": record_transcript(run.data, run.tick.cutoff, record)}


def _error(last: Attempt) -> str:
    if last.result.outcome is Outcome.REFUSED:
        return f"refused by the cutoff guard: {last.result.refusal}"
    if last.problems:
        return "; ".join(last.problems)
    return f"the last session ended: {last.result.outcome.value}"
