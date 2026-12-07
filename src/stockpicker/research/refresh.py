"""Each tick's research set: refresh what is stale, then fix the set.

`fix_research_set` runs at a tick, before the briefing. Its subjects are the
market overview (`market`), then each universe symbol, whatever any picker
did. As of now, a subject is stale when it has no dossier or its latest is
older than the experiment's `dossier_max_age`. Each stale subject gets a
researcher job (`stockpicker.research.researcher`), `concurrency` at a
time; a job's dossier is stored once it and the jobs before it finish,
created at that instant. Each session passes the cutoff guard
(`stockpicker.pickers.cutoff`) at the tick's instant. A failed or refused
job stores nothing, so the subject's previous dossier stays. When every job
is done, the set is fixed: as of that instant, each subject's latest dossier.

The set is recorded as each run's `research-set` event. Its data:

    schema      1
    as_of       the instant the set was fixed
    max_age     the dossier maximum age, as a duration
    researcher  what wrote the dossiers: {prompt_version, model, effort}
    dossiers    [{subject, dossier, created, age}]: the market, then the universe in
                order; `dossier` is its pointer and `age` the time from `created` to
                `as_of`, all null for a subject with no dossier yet
    refreshes   one per stale subject: {subject, outcome, dossier, error, attempts,
                duration_ms, tokens, sessions}; `outcome` is `dossier` (stored),
                `failed`, `usage-limit`, `refused` (the cutoff guard's reason is the
                `error`), or `not-started` (the usage limit halted research first);
                each session {model, outcome, exit, duration_ms, tokens, problems,
                transcript} as the picker's

Every run of an experiment ticking at one instant records the same set, so a
refresh appears in each of their events: count its tokens once. A transcript
record is the picker's, with `experiment` and `subject` for `run` and `tick`.

`served` turns a recorded set into the picker's `research/` files: the index,
`contents.md`; the market's dossier, `overview.md`; and `<SYMBOL>.md` per
symbol's, each headed by when it was created and its age. No ticker can
spell either fixed name, in any case.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from stockpicker.core.config import ExperimentConfig
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_duration, format_instant, parse_instant
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.filed import FiledError, record_transcript
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.interface import Research
from stockpicker.pickers.session import Clock, Outcome, Tokens
from stockpicker.research.dossiers import (
    MARKET,
    Dossier,
    Researcher,
    latest,
    read_dossier,
    store_dossier,
    stored_dossiers,
)
from stockpicker.research.researcher import Attempt, Job, research, researcher

SCHEMA = 1
INDEX = "contents.md"
OVERVIEW = "overview.md"
STORED = "dossier"
FAILED = "failed"
USAGE_LIMIT = "usage-limit"
REFUSED = "refused"
NOT_STARTED = "not-started"


@dataclass(frozen=True)
class ResearchInputs:
    """What a refresh reads and drives: the experiment, the data directory, the clock that
    stamps dossiers (`now`), and the clock that times sessions."""

    config: ExperimentConfig
    data: DataDir
    now: Callable[[], datetime]
    clock: Clock = time.monotonic


def fix_research_set(inputs: ResearchInputs, tick_at: datetime) -> dict[str, Any]:
    """Refreshes the stale subjects, then fixes the set; returns its event data."""
    config = inputs.config
    who = researcher(config.researcher.agent)
    subjects = [MARKET, *config.universe.symbols]
    started = inputs.now()
    dossiers = stored_dossiers(inputs.data)
    held = latest(dossiers, subjects, who, started)
    stale = [s for s in subjects if _stale(held.get(s), started, config.dossier_max_age)]
    filed = _refresh(inputs, _Batch(stale, started, tick_at, who))
    dossiers += [dossier for _, dossier in filed if dossier is not None]
    as_of = inputs.now()
    fixed = latest(dossiers, subjects, who, as_of)
    return {
        "schema": SCHEMA,
        "as_of": format_instant(as_of),
        "max_age": format_duration(config.dossier_max_age),
        "researcher": who.to_data(),
        "dossiers": [_entry(s, fixed.get(s), as_of) for s in subjects],
        "refreshes": [entry for entry, _ in filed],
    }


def _stale(held: Dossier | None, now: datetime, max_age: timedelta) -> bool:
    return held is None or now - held.created > max_age


@dataclass(frozen=True)
class _Batch:
    subjects: Sequence[str]
    now: datetime
    tick_at: datetime
    researcher: Researcher


def _refresh(inputs: ResearchInputs, batch: _Batch) -> list[tuple[dict[str, Any], Dossier | None]]:
    """Each stale subject's refresh, run `concurrency` at a time. Each is filed once it and
    every subject before it have finished, so the files' order never depends on timing."""
    agent = inputs.config.researcher.agent
    halted = threading.Event()
    guard = CutoffGuard(inputs.data, batch.tick_at)
    with ThreadPoolExecutor(max_workers=inputs.config.researcher.concurrency) as pool:
        futures = [
            pool.submit(research, Job(s, batch.now, agent), halted, guard, inputs.clock)
            for s in batch.subjects
        ]
        return [
            _file(inputs, batch, subject, future.result())
            for subject, future in zip(batch.subjects, futures, strict=True)
        ]


def _file(
    inputs: ResearchInputs, batch: _Batch, subject: str, attempts: Sequence[Attempt]
) -> tuple[dict[str, Any], Dossier | None]:
    """Files a job's transcripts and any dossier; returns its refresh entry and dossier."""
    sessions: list[dict[str, Any]] = []
    tokens, duration = Tokens(), 0
    for number, attempt in enumerate(attempts, start=1):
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
            "experiment": inputs.config.name,
            "subject": subject,
            "session": number,
            "purpose": "research",
            "argv": list(attempt.argv),
            **summary,
            "refusal": result.refusal,
            "events": result.events,
            "stderr": result.stderr,
        }
        pointer = record_transcript(inputs.data, batch.tick_at, record)
        sessions.append({**summary, "transcript": pointer})
        tokens += result.tokens
        duration += result.duration_ms
    outcome, error, stored = _outcome(attempts), None, None
    last = attempts[-1] if attempts else None
    if last is not None and last.dossier is not None:
        stored = store_dossier(inputs.data, subject, inputs.now(), batch.researcher, last.dossier)
    else:
        error = _error(outcome, last)
    entry = {
        "subject": subject,
        "outcome": outcome,
        "dossier": None if stored is None else stored.pointer,
        "error": error,
        "attempts": len(attempts),
        "duration_ms": duration,
        "tokens": tokens.to_data(),
        "sessions": sessions,
    }
    return entry, stored


def _outcome(attempts: Sequence[Attempt]) -> str:
    if not attempts:
        return NOT_STARTED
    last = attempts[-1]
    if last.dossier is not None:
        return STORED
    if last.result.outcome is Outcome.REFUSED:
        return REFUSED
    return USAGE_LIMIT if last.result.outcome is Outcome.USAGE_LIMIT else FAILED


def _error(outcome: str, last: Attempt | None) -> str:
    if last is None:
        return "the usage limit halted research before this subject started"
    if outcome == USAGE_LIMIT:
        return "the Claude usage limit is reached"
    if outcome == REFUSED:
        return f"refused by the cutoff guard: {last.result.refusal}"
    if last.problems:
        return "; ".join(last.problems)
    return f"the last session ended: {last.result.outcome.value}"


def _entry(subject: str, dossier: Dossier | None, as_of: datetime) -> dict[str, Any]:
    if dossier is None:
        return {"subject": subject, "dossier": None, "created": None, "age": None}
    age = timedelta(seconds=int((as_of - dossier.created).total_seconds()))
    return {
        "subject": subject,
        "dossier": dossier.pointer,
        "created": format_instant(dossier.created),
        "age": format_duration(age),
    }


INDEX_HEAD = """\
# Research for this tick

Fixed at {as_of}. A researcher session with web access wrote each dossier at
the time shown; its age is how long before {as_of} that was. A dossier is
written afresh once it is older than {max_age}.

| Subject | File | Created | Age |
| --- | --- | --- | --- |
"""
DOSSIER_HEAD = "> {subject}: created {created}, {age} before this tick's research was fixed.\n\n"


@dataclass(frozen=True)
class _Served:
    subject: str
    dossier: Dossier | None
    age: str | None


def served(data: DataDir, research_set: Mapping[str, Any]) -> Research:
    """The `research/` files of a recorded research set."""
    try:
        as_of = parse_instant(str(research_set["as_of"]))
        max_age = str(research_set["max_age"])
        entries = [_read_entry(data, e) for e in research_set["dossiers"]]
    except (KeyError, TypeError, ValueError, FiledError) as error:
        raise LedgerError(f"bad research set: {error}") from error
    index = INDEX_HEAD.format(as_of=format_instant(as_of), max_age=max_age)
    files: dict[str, str] = {}
    for entry in entries:
        name = OVERVIEW if entry.subject == MARKET else f"{entry.subject}.md"
        if entry.dossier is None:
            index += f"| {entry.subject} | none yet | | |\n"
            continue
        created = format_instant(entry.dossier.created)
        index += f"| {entry.subject} | `{name}` | {created} | {entry.age} |\n"
        head = DOSSIER_HEAD.format(subject=entry.subject, created=created, age=entry.age)
        files[name] = head + entry.dossier.text
    return Research({INDEX: index, **files})


def _read_entry(data: DataDir, entry: Mapping[str, Any]) -> _Served:
    subject, pointer = str(entry["subject"]), entry["dossier"]
    if pointer is None:
        return _Served(subject, None, None)
    dossier = read_dossier(data, str(pointer))
    if dossier.subject != subject:
        raise ValueError(f"{pointer} is a dossier of {dossier.subject}, not {subject}")
    return _Served(subject, dossier, str(entry["age"]))
