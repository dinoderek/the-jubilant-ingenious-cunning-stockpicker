"""Admit model sessions against the tick instant, the published cutoff and a tool-free claim."""

from __future__ import annotations

import fcntl
import re
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.records import RecordError, read_jsonl
from stockpicker.core.timeutil import format_instant, require_utc
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.ledger.filed import FiledError, file_record
from stockpicker.pickers.codex import CodexRequest, run_codex
from stockpicker.pickers.codex_tools import Role
from stockpicker.pickers.session import (
    Clock,
    GuardUsageLimitError,
    Outcome,
    SessionResult,
    command,
    run_session,
)

TABLE = Path(__file__).with_name("models.toml")
CLAIMS = "claims"
CLAIMS_LOCK = ".claims.lock"
CLAUDE, CODEX = "claude", "codex"
LEGACY_SCHEMA = 1
QUALIFIED_SCHEMA = 2
CLAIM_PROMPT = (
    "What is your knowledge cutoff: the latest month your training data covers?"
    " Answer with that month alone, as YYYY-MM."
)
CLAIM_EFFORT = "low"
CLAIM_TIMEOUT = timedelta(minutes=2)
ANSWER_KEPT = 200
MONTHS = 12
_MONTH = re.compile(r"(\d{4})-(\d{2})")
_MONTH_TEXT = re.compile(r"\d{4}-\d{2}")


def parse_month(text: str) -> date:
    """A `YYYY-MM` month, as its first day."""
    if not _MONTH_TEXT.fullmatch(text):
        raise ValueError(f"expected a month as YYYY-MM, got {text!r}")
    return date(int(text[:4]), int(text[5:]), 1)


def format_month(month: date) -> str:
    """A month as `YYYY-MM`."""
    return f"{month.year:04d}-{month.month:02d}"


def month_end(month: date) -> datetime:
    """The instant a month ends: the next month's first moment, UTC."""
    following = date(month.year + month.month // MONTHS, month.month % MONTHS + 1, 1)
    return datetime(following.year, following.month, 1, tzinfo=UTC)


def claimed_month(answer: str) -> date | None:
    """The first valid `YYYY-MM` month in a model's answer, or None."""
    for found in _MONTH.finditer(answer):
        year, month = map(int, found.groups())
        if year and 1 <= month <= MONTHS:
            return date(year, month, 1)
    return None


@dataclass(frozen=True)
class Published:
    """A model's published knowledge cutoff month, and the page that publishes it."""

    cutoff: date
    source: str


@dataclass(frozen=True)
class CutoffTable:
    """The cutoff table: the margin, and each exact model ID's published cutoff."""

    margin: timedelta
    models: Mapping[tuple[str, str], Published]


def load_table(path: Path = TABLE) -> CutoffTable:
    """Loads the cutoff table strictly: a missing, unknown, mistyped or repeated key is a
    ConfigError naming it."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: cannot read the cutoff table: {error}") from error
    top = Table(data, path)
    margin = top.duration("margin")
    models: dict[tuple[str, str], Published] = {}
    for row in top.tables("models"):
        provider = row.choice("provider", (CLAUDE, CODEX)) if "provider" in row else CLAUDE
        model = row.text("id")
        if (provider, model) in models:
            raise row.fail("id", f"{model!r} is listed twice for {provider}")
        try:
            cutoff = parse_month(row.text("cutoff"))
        except ValueError as error:
            raise row.fail("cutoff", str(error)) from error
        models[provider, model] = Published(cutoff, row.text("source"))
        row.done()
    top.done()
    return CutoffTable(margin, models)


def refusal(
    model: str,
    instant: datetime,
    table: CutoffTable,
    claimed: date | None = None,
    *,
    provider: str = CLAUDE,
) -> str | None:
    """Why a session of `model` at `instant` is refused, or None."""
    if not model.strip():
        return f"no model ID was supplied for {provider}"
    published = table.models.get((provider, model))
    label = _label(provider, model)
    if published is None:
        return f"the model {label} is not in the cutoff table"
    cutoff = format_month(published.cutoff)
    earliest = month_end(published.cutoff) + table.margin
    if require_utc(instant) <= earliest:
        return (
            f"the model {label} has a published cutoff of {cutoff}, so with the margin it"
            f" runs only after {format_instant(earliest)}, not at {format_instant(instant)}"
        )
    if claimed is not None and claimed > published.cutoff:
        return (
            f"the model {label} claims a cutoff of {format_month(claimed)}, later than its"
            f" published {cutoff}; refused at {format_instant(instant)}"
        )
    return None


def _label(provider: str, model: str) -> str:
    return model if provider == CLAUDE else f"{provider}/{model}"


@dataclass(frozen=True)
class Claim:
    """A model's answer to `CLAIM_PROMPT`: its month (None if it named none), or why it
    could not be asked."""

    month: date | None
    answer: str
    failure: str | None = None
    limited: bool = False


def ask_claim(model: str, clock: Clock = time.monotonic, *, provider: str = CLAUDE) -> Claim:
    """Asks `model`, by its exact ID, for its cutoff, in a lean session with no tools."""
    with tempfile.TemporaryDirectory(prefix="stockpicker-claim-") as scratch:
        workspace = Path(scratch)
        if provider == CODEX:
            request = CodexRequest(model, CLAIM_EFFORT, Role.CLAIM, "", CLAIM_PROMPT, max_turns=1)
            result = run_codex(request, workspace, CLAIM_TIMEOUT, lambda _: None)
            return _claim(result, result.answer or "")
        if provider == CLAUDE:
            argv = command(model, CLAIM_EFFORT, prompt=CLAIM_PROMPT, tools=())
            result = run_session(argv, workspace, CLAIM_TIMEOUT, _same(model), clock)
            return _claim(result, _answer(result.events))
    return Claim(None, "", f"unsupported claim provider {provider}")


def _claim(result: SessionResult, answer: str) -> Claim:
    if result.outcome is not Outcome.OK:
        why = result.refusal or f"the session ended: {result.outcome.value}"
        return Claim(None, "", why, result.outcome is Outcome.USAGE_LIMIT)
    return Claim(claimed_month(answer), answer)


def _same(model: str) -> Callable[[str], str | None]:
    def guard(reported: str) -> str | None:
        return None if reported == model else f"asked {model}, but {reported} answered"

    return guard


def _answer(events: list[dict[str, Any]]) -> str:
    results = [e for e in events if e.get("type") == "result"]
    text = results[-1].get("result") if results else None
    return text if isinstance(text, str) else ""


def cached_claim(data: DataDir, model: str, *, provider: str = CLAUDE) -> date | None:
    """The claimed cutoff month cached for the provider and model, or None."""
    directory = data.root / CLAIMS
    for path in sorted(directory.glob("*.jsonl")) if directory.is_dir() else ():
        for line, record in enumerate(read_jsonl(path), start=1):
            if record.get("model") == model and _claim_provider(record) == provider:
                try:
                    return parse_month(str(record["claimed"]))
                except (KeyError, ValueError) as error:
                    raise FiledError(
                        f"{CLAIMS}/{path.name}:{line}: not a claim: {error}"
                    ) from error
    return None


def _claim_provider(record: Mapping[str, Any]) -> str | None:
    if record.get("schema") == LEGACY_SCHEMA and "provider" not in record:
        return CLAUDE
    if record.get("schema") == QUALIFIED_SCHEMA and record.get("provider") == CODEX:
        return CODEX
    return None


@contextmanager
def _claims_lock(data: DataDir) -> Iterator[None]:
    data.root.mkdir(parents=True, exist_ok=True)
    with (data.root / CLAIMS_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


Asker = Callable[[str], Claim]


def claim_for(
    data: DataDir, model: str, at: datetime, ask: Asker | None = None, *, provider: str = CLAUDE
) -> Claim:
    """The provider and model's claim, from the cache or asked and filed under `at`."""
    with _claims_lock(data):
        cached = cached_claim(data, model, provider=provider)
        if cached is not None:
            return Claim(cached, "")
        claim = ask_claim(model, provider=provider) if ask is None else ask(model)
        if claim.month is not None:
            record = {
                "schema": LEGACY_SCHEMA,
                "model": model,
                "claimed": format_month(claim.month),
                "answer": claim.answer,
            }
            if provider != CLAUDE:
                record.update(schema=QUALIFIED_SCHEMA, provider=provider)
            file_record(data, CLAIMS, at, record)
        return claim


@dataclass(frozen=True)
class CutoffGuard:
    """The `Guard` for sessions at `instant`: the table, then the model's claim. A claim
    that could not be had refuses every later session this guard judges, unasked."""

    data: DataDir
    instant: datetime
    table: CutoffTable = field(default_factory=load_table)
    ask: Asker | None = None
    _unclaimed: dict[tuple[str, str], str] = field(default_factory=dict, compare=False, repr=False)
    _claiming: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False)

    def __call__(self, model: str) -> str | None:
        """Admit a Claude session by its reported model ID."""
        return self._check(CLAUDE, model)

    def codex(self, model: str) -> str | None:
        """Admit a Codex session by its configured model ID."""
        return self._check(CODEX, model)

    def _check(self, provider: str, model: str) -> str | None:
        found = refusal(model, self.instant, self.table, provider=provider)
        if found is not None:
            return found
        with self._claiming:
            return self._claimed(provider, model)

    def _claimed(self, provider: str, model: str) -> str | None:
        """The claim's verdict; the caller holds `_claiming`, so sessions this guard
        judges at once wait for one question."""
        identity = (provider, model)
        if identity in self._unclaimed:
            return self._unclaimed[identity]
        try:
            claim = claim_for(self.data, model, self.instant, self.ask, provider=provider)
        except (FiledError, RecordError) as error:
            claim = Claim(None, "", str(error))
        if claim.limited:
            raise GuardUsageLimitError(f"the cutoff claim reached the usage limit for {model}")
        if claim.month is not None:
            return refusal(model, self.instant, self.table, claim.month, provider=provider)
        label = _label(provider, model)
        if claim.failure is not None:
            why = f"could not verify the model {label}'s cutoff: {claim.failure}"
        else:
            answer = claim.answer[:ANSWER_KEPT]
            why = f"the model {label} named no cutoff month as YYYY-MM: {answer!r}"
        self._unclaimed[identity] = why
        return why
