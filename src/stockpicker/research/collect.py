"""One tick's research products for a universe: the researcher sessions and their outputs.

`collect_products` runs at a resolved universe's instant, the tick's cutoff:

1. The market feed and each symbol's ticker feed, `concurrency` sessions at a
   time, over the window from the previous cutoff (`ResearchTick.since`). A
   ticker feed is given the symbol's company file as it stood before the
   cutoff, if it has one, so that it flags only news the file does not cover;
   a company file written at this tick is never the one given, so a resumed
   collection gives the same file.
2. Then each symbol's company file, if `stockpicker.research.bar.trigger`
   says so: it has none, its ticker feed flags it, or its current one is
   below the bar at the cutoff, judged with the symbol's earnings dates at
   or before it.

Every session is a fresh researcher session (`stockpicker.research.researcher`
`attempts`): web search, web fetch and file writing only, past the cutoff
guard at the cutoff, with its product's budget in its prompt and its turn limit
on its launch, tried `1 + retries` times until it writes a product of
the right shape (`stockpicker.research.products.structure`). Its product is
then reviewed in two steps. The mechanical check
(`stockpicker.research.citations.check`) drops the items without an allowed
source dated by the cutoff; the reviewer (`stockpicker.research.review`), a
fresh session of its own with web fetch and file tools only, is given each of
the rest with what the researcher session that wrote it fetched from its cited
URL (`stockpicker.research.evidence`), fetches a cited page only when that
record falls short, and drops the items it flags. An item whose source an
earlier review confirmed (`stockpicker.research.verified`: one at an earlier
instant, or a feed's at this one for a company file) is given as verified instead,
and its source is not checked again. A round that loses more than half its items,
to both steps together, is run once more from a fresh researcher session; losing
more than half again records the output as rejected, with no items served. A
reviewer that cannot give a verdict on every item fails the output.

Each output is filed with its drops, its last round's evidence and source
verdicts, and each session's web searches and fetches
(`stockpicker.research.toolcalls.counts`, `stockpicker.research.outputs`) as soon as
it and every earlier job of its stage have finished, so the files' order never
depends on timing. An output already filed for the instant, window and
settings is reused, so a repeat runs no session and writes nothing.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol
from stockpicker.data.earnings import earnings_as_of
from stockpicker.ledger.filed import record_transcript
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.session import Clock, Guard, Outcome, command
from stockpicker.research import bar, review
from stockpicker.research.citations import Checked, Kept, check, sections
from stockpicker.research.evidence import Records, recorded
from stockpicker.research.outputs import (
    FAILED,
    REFUSED,
    REJECTED,
    SAVED,
    Output,
    OutputKey,
    company_file_before,
    current_company_file,
    file_output,
    find_output,
)
from stockpicker.research.products import (
    COMPANY_PRODUCT,
    MARKET,
    MARKET_PRODUCT,
    MATERIAL_EVENTS,
    PROMPT_VERSION,
    TICKER_PRODUCT,
    Product,
    covering,
    prompt,
    read_flag,
    structure,
)
from stockpicker.research.researcher import TOOLS, Attempt, Launch, attempts
from stockpicker.research.review import REVIEWER, Given, Verdict
from stockpicker.research.toolcalls import counts
from stockpicker.research.verified import Reviewer, Scope, Verified, lookup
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


ROUNDS = 2
"""How often a product is tried: once, and once more if it lost more than half its items."""


@dataclass(frozen=True)
class _Job:
    product: Product
    subject: str
    key: OutputKey
    trigger: str | None = None
    given: Output | None = None
    """A ticker feed: the company file its researcher is told about."""


@dataclass
class _Run:
    data: DataDir
    tick: ResearchTick
    guard: Guard
    clock: Clock
    halted: threading.Event = field(default_factory=threading.Event)
    verified: Verified = field(default_factory=Verified)
    """The sources earlier reviews confirmed, for the stage being run."""


@dataclass(frozen=True)
class _Round:
    """One try at a product: the researcher's sessions, the mechanical check's verdict on
    what it wrote, the fetch results the session that wrote it recorded, what the
    reviewer was given of each item's source, its sessions, its verdicts, and the
    product after review. Each is empty or None once an earlier step gave nothing to go
    on."""

    research: Sequence[Attempt]
    checked: Checked | None = None
    evidence: Sequence[Mapping[str, str]] = ()
    givens: Sequence[Given] = ()
    review: Sequence[Attempt] = ()
    verdicts: Sequence[Verdict] = ()
    final: Checked | None = None

    @property
    def items(self) -> list[Kept]:
        """The items the reviewer was asked about."""
        return [] if self.checked is None else review.items_of(self.checked)

    @property
    def written(self) -> int:
        """How many items the researcher wrote."""
        return 0 if self.checked is None else len(self.checked.drops) + len(self.items)

    @property
    def lossy(self) -> bool:
        """Whether both steps together dropped more than half the items written."""
        return self.final is not None and 2 * len(self.final.drops) > self.written


def collect_products(data: DataDir, tick: ResearchTick, clock: Clock = time.monotonic) -> Products:
    """Collects the tick's research products (module docstring)."""
    run = _Run(data, tick, CutoffGuard(data, tick.cutoff), clock)
    symbols = tick.universe.symbols
    feeds = [_job(tick, MARKET_PRODUCT, MARKET)] + [_ticker_job(data, tick, s) for s in symbols]
    filed = _stage(_verified(run, ()), feeds)
    tickers = {s: filed[s] for s in symbols if s in filed}
    company = [_company_job(run, s, tickers.get(s)) for s in symbols]
    written = _stage(_verified(run, (MARKET_PRODUCT.name, TICKER_PRODUCT.name)), company)
    files = {s: written[s] for s in symbols if s in written}
    return Products(filed.get(MARKET), tickers, files)


def _job(tick: ResearchTick, product: Product, subject: str, trigger: str | None = None) -> _Job:
    agent, reviewer = tick.settings.agents[product.name], tick.settings.agents[REVIEWER]
    settings = {
        "prompt_version": PROMPT_VERSION,
        "review_version": review.REVIEW_VERSION,
        "model": agent.model,
        "effort": agent.effort,
        **tick.settings.budgets[product.name].to_data(),
        "sources": list(tick.settings.sources),
        "reviewer": {"model": reviewer.model, "effort": reviewer.effort},
    }
    key = OutputKey(
        tick.universe.universe, tick.cutoff, tick.since, product.name, subject, settings
    )
    return _Job(product, subject, key, trigger)


def _ticker_job(data: DataDir, tick: ResearchTick, symbol: Symbol) -> _Job:
    """The symbol's ticker-feed job, with the company file it had before the cutoff."""
    given = company_file_before(data, tick.universe.universe, symbol, tick.cutoff)
    return replace(_job(tick, TICKER_PRODUCT, symbol), given=given)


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


def _verified(run: _Run, earlier: Sequence[str]) -> _Run:
    """The run, for a stage after the stages of the `earlier` products, with the sources
    earlier reviews confirmed."""
    tick, agent = run.tick, run.tick.settings.agents[REVIEWER]
    reviewer = Reviewer(review.REVIEW_VERSION, agent.model, agent.effort)
    scope = Scope(tick.universe.universe, tick.cutoff, reviewer, frozenset(earlier))
    return replace(run, verified=lookup(run.data, scope))


def _stage(run: _Run, jobs: Sequence[_Job | None]) -> dict[str, Output]:
    """Runs the jobs with no output yet, `concurrency` at a time, then files each job's
    output in order; returns every job's output by subject."""
    wanted = [job for job in jobs if job is not None]
    found = {job.subject: find_output(run.data, job.key) for job in wanted}
    todo = [job for job in wanted if found[job.subject] is None]
    with ThreadPoolExecutor(max_workers=run.tick.settings.concurrency) as pool:
        futures = [pool.submit(_produce, run, job) for job in todo]
        for job, future in zip(todo, futures, strict=True):
            found[job.subject] = _file(run, job, future.result())
    return {subject: output for subject, output in found.items() if output is not None}


def _produce(run: _Run, job: _Job) -> list[_Round]:
    """The job's rounds: one, and a second if the first lost more than half its items."""
    rounds: list[_Round] = []
    for _ in range(ROUNDS):
        rounds.append(_round(run, job))
        if not rounds[-1].lossy:
            break
    return rounds


def _round(run: _Run, job: _Job) -> _Round:
    """A fresh researcher session loop, the mechanical check of what it wrote, and the
    reviewer's verdict on the items that passed."""
    done = _research(run, job)
    text = done[-1].output if done else None
    if text is None:
        return _Round(done)
    tick = run.tick
    checked = check(sections(text), job.product.sections, tick.settings.sources, tick.cutoff)
    evidence = recorded(done[-1].result.events)
    items = review.items_of(checked)
    if not items:
        return _Round(done, checked, evidence, final=checked)
    givens = review.given(items, Records(evidence), run.verified)
    judged = _review(run, job, items, givens)
    verdicts = review.read_verdicts(judged[-1].output if judged else None, givens)
    if isinstance(verdicts, str):
        return _Round(done, checked, evidence, givens, judged)
    final = review.apply(checked, verdicts)
    return _Round(done, checked, evidence, givens, judged, verdicts, final)


def _research(run: _Run, job: _Job) -> list[Attempt]:
    tick = run.tick
    agent, budget = tick.settings.agents[job.product.name], tick.settings.budgets[job.product.name]
    window = (tick.since, tick.cutoff)
    product, given = job.product, job.given
    if given is not None:
        product = covering(product, given.instant, given.body(MATERIAL_EVENTS))
    task = prompt(product, job.subject, window, tick.settings.sources, budget)
    argv = command(agent.model, agent.effort, prompt=task, tools=TOOLS, max_turns=budget.turns)
    launch = Launch(argv, job.product.output, agent)

    def shape(text: str | None) -> tuple[str, ...]:
        return structure(job.product, job.subject, text)

    return attempts(launch, shape, run.halted, run.guard, run.clock)


def _review(run: _Run, job: _Job, items: Sequence[Kept], givens: Sequence[Given]) -> list[Attempt]:
    """The reviewer's sessions on `items`, each given what `givens` says of its source."""
    tick = run.tick
    agent = tick.settings.agents[REVIEWER]
    title = job.product.headings(job.subject)[0].removeprefix("# ")
    task = review.prompt(title, tick.cutoff, tick.settings.sources, items, givens)
    argv = command(agent.model, agent.effort, prompt=task, tools=review.TOOLS)

    def shape(text: str | None) -> tuple[str, ...]:
        return review.check(text, givens)

    return attempts(Launch(argv, review.OUTPUT, agent), shape, run.halted, run.guard, run.clock)


def _file(run: _Run, job: _Job, rounds: Sequence[_Round]) -> Output | None:
    """Files the job's transcripts and its output; None when the usage limit stopped it,
    or cut its retries short, or it never started, so nothing is filed for it."""
    sessions = _transcripts(run, job, rounds)
    if _halted(run, job, rounds[-1]):
        return None
    record: dict[str, Any] = {
        "universe_id": run.tick.universe.id,
        "outcome": SAVED,
        "error": None,
        "text": None,
        "sections": [],
        "drops": [],
        "flag": None,
        "company_file": None if job.given is None else job.given.pointer,
        "trigger": job.trigger,
        "bar": None,
        "rounds": _tally(rounds),
        "evidence": list(rounds[-1].evidence),
        "verdicts": _verdicts(rounds[-1]),
        "sessions": sessions,
    }
    record.update(_outcome(run, job, rounds[-1]))
    return file_output(run.data, job.key, record)


def _halted(run: _Run, job: _Job, last: _Round) -> bool:
    """Whether the usage limit stopped the job before it was done: before its first
    session, in its last one, or before a retry it had left, in the researcher's sessions
    or the reviewer's."""
    agents = run.tick.settings.agents
    if _stopped(run, last.research, agents[job.product.name].retries):
        return True
    return bool(last.items) and _stopped(run, last.review, agents[REVIEWER].retries)


def _stopped(run: _Run, done: Sequence[Attempt], retries: int) -> bool:
    if not done:
        return True
    last = done[-1]
    if last.result.outcome is Outcome.USAGE_LIMIT:
        return True
    final = last.output is not None or last.result.outcome is Outcome.REFUSED
    return run.halted.is_set() and not final and len(done) < 1 + retries


def _outcome(run: _Run, job: _Job, last: _Round) -> dict[str, Any]:
    """The last round's verdict as the output's fields: failed or refused with no product
    or no review, rejected if it lost more than half its items, else saved."""
    text = last.research[-1].output
    if text is None:
        return _failure(last.research[-1], "")
    if last.final is None:
        return _failure(last.review[-1], "the reviewer: ")
    drops = [drop.to_data() for drop in last.final.drops]
    if last.lossy:
        error = f"it lost {len(drops)} of the {last.written} items it wrote, more than half"
        return {"outcome": REJECTED, "error": error, "text": text, "drops": drops}
    return {"text": text, "drops": drops, **_extras(run, job, text, last.final)}


def _failure(last: Attempt, who: str) -> dict[str, Any]:
    """A failed or refused output, and why, from its last session."""
    refused = last.result.outcome is Outcome.REFUSED
    return {"outcome": REFUSED if refused else FAILED, "error": who + _error(last)}


def _extras(run: _Run, job: _Job, text: str, final: Checked) -> dict[str, Any]:
    """The reviewed product's items, and a ticker feed's flag or a company file's bar."""
    tick = run.tick
    extra: dict[str, Any] = {"sections": final.sections_data()}
    if job.product is TICKER_PRODUCT:
        flag = read_flag(sections(text))
        extra["flag"] = None if isinstance(flag, str) else flag.to_data()
    if job.product is COMPANY_PRODUCT:
        cited = {heading: tuple(k.source for k in items) for heading, items in final.kept}
        earnings = earnings_as_of(run.data, Symbol(job.subject), tick.cutoff) or ()
        extra["bar"] = list(bar.problems(tick.cutoff, cited, earnings))
    return extra


def _tally(rounds: Sequence[_Round]) -> list[dict[str, int]]:
    """Each round that was reviewed: the items it wrote, dropped and had judged; those
    judged given a record of their source, or given it as verified; and those whose
    source the reviewer checked on the record alone or by a fetch."""
    tallied = []
    for one in rounds:
        if one.final is None:
            continue
        checked = [verdict.checked for verdict in one.verdicts]
        tallied.append(
            {
                "items": one.written,
                "dropped": len(one.final.drops),
                "reviewed": len(one.items),
                "recorded": sum(given.record is not None for given in one.givens),
                "verified": sum(given.verified is not None for given in one.givens),
                "on_record": checked.count(review.RECORD),
                "fetched": checked.count(review.FETCH),
            }
        )
    return tallied


def _verdicts(last: _Round) -> list[dict[str, str | None]]:
    """The reviewer's verdict on each item it judged in the last round, with its source
    and when an earlier review confirmed it, if it was given so; none if it gave no
    usable verdict."""
    if not last.verdicts:
        return []
    return [
        {
            "section": kept.item.section,
            **kept.source.to_data(),
            **verdict.to_data(),
            "verified": None if given.verified is None else format_instant(given.verified),
        }
        for kept, given, verdict in zip(last.items, last.givens, last.verdicts, strict=True)
    ]


@dataclass(frozen=True)
class _Session:
    """Which session of a round a transcript is: its purpose, round and number."""

    purpose: str
    round: int
    number: int


def _transcripts(run: _Run, job: _Job, rounds: Sequence[_Round]) -> list[dict[str, Any]]:
    """Files every session's transcript, in the order they ran, and summarises each."""
    filed: list[dict[str, Any]] = []
    for number, one in enumerate(rounds, start=1):
        for purpose, done in (("research", one.research), ("review", one.review)):
            for session, attempt in enumerate(done, start=1):
                where = _Session(purpose, number, session)
                filed.append(_transcript(run, job, where, attempt))
    return filed


def _transcript(run: _Run, job: _Job, where: _Session, attempt: Attempt) -> dict[str, Any]:
    result = attempt.result
    summary = {
        "purpose": where.purpose,
        "round": where.round,
        "model": result.model,
        "outcome": result.outcome.value,
        "exit": result.exit,
        "duration_ms": result.duration_ms,
        "tokens": result.tokens.to_data(),
        **counts(result.events),
        "problems": list(attempt.problems),
    }
    record = {
        "universe": run.tick.universe.universe,
        "product": job.product.name,
        "subject": job.subject,
        "session": where.number,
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
