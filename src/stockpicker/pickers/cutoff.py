"""The cutoff guard: no model session runs at an instant its model may remember.

The cutoff table, `models.toml` beside this module, maps each exact model ID
a session may report to its published knowledge cutoff, a month, with the
page that publishes it; its `margin` is how long after that month's end the
model is first allowed. A cutoff month counts as ending when the next month
starts. `refusal` is the rule, for a session at an instant:

1. An ID missing from the table is refused.
2. An instant not later than the cutoff's end plus the margin is refused.
3. A model that claims a later cutoff month than the table's is refused; an
   earlier or equal claim is ignored.

The claim is the model's own answer to `CLAIM_PROMPT`, asked by its exact ID
in a lean session with no tools (`stockpicker.pickers.session`), whose own
reported ID must be the one asked. The first `YYYY-MM` in the answer is the
claim. That session is not recorded: only its answer is kept, and its few
tokens are in no report. It is asked once per model ID and cached in the data directory's
`claims/`, one JSON line per model, filed under the instant of the session
that asked:

    schema   1
    model    the exact model ID
    claimed  the claimed cutoff month, `YYYY-MM`
    answer   the model's whole answer

The lookup, the question and the filing hold `.claims.lock` in the data
directory, so concurrent sessions, in any process, ask once. A question that
fails, or an answer with no month in it, refuses the session and is not
cached in the data directory, so a later tick asks again; the guard object
remembers it, so the sessions it judges after that are refused unasked.

`CutoffGuard` is the `Guard` every picker and researcher session passes: at
the session's tick instant, the table first, then the claim.
"""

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
from stockpicker.core.records import read_jsonl
from stockpicker.core.timeutil import format_instant, require_utc
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.ledger.filed import FiledError, file_record
from stockpicker.pickers.session import Clock, Outcome, command, run_session

TABLE = Path(__file__).with_name("models.toml")
CLAIMS = "claims"
CLAIMS_LOCK = ".claims.lock"
SCHEMA = 1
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
        if 1 <= int(found.group(2)) <= MONTHS:
            return date(int(found.group(1)), int(found.group(2)), 1)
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
    models: Mapping[str, Published]


def load_table(path: Path = TABLE) -> CutoffTable:
    """Loads the cutoff table strictly: a missing, unknown, mistyped or repeated key is a
    ConfigError naming it."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: cannot read the cutoff table: {error}") from error
    top = Table(data, path)
    margin = top.duration("margin")
    models: dict[str, Published] = {}
    for row in top.tables("models"):
        model = row.text("id")
        if model in models:
            raise row.fail("id", f"{model!r} is listed twice")
        try:
            cutoff = parse_month(row.text("cutoff"))
        except ValueError as error:
            raise row.fail("cutoff", str(error)) from error
        models[model] = Published(cutoff, row.text("source"))
        row.done()
    top.done()
    return CutoffTable(margin, models)


def refusal(
    model: str, instant: datetime, table: CutoffTable, claimed: date | None = None
) -> str | None:
    """Why a session of `model` at `instant` is refused (module docstring), or None."""
    published = table.models.get(model)
    if published is None:
        return f"the model {model} is not in the cutoff table"
    cutoff = format_month(published.cutoff)
    earliest = month_end(published.cutoff) + table.margin
    if require_utc(instant) <= earliest:
        return (
            f"the model {model} has a published cutoff of {cutoff}, so with the margin it"
            f" runs only after {format_instant(earliest)}, not at {format_instant(instant)}"
        )
    if claimed is not None and claimed > published.cutoff:
        return (
            f"the model {model} claims a cutoff of {format_month(claimed)}, later than its"
            f" published {cutoff}; refused at {format_instant(instant)}"
        )
    return None


@dataclass(frozen=True)
class Claim:
    """A model's answer to `CLAIM_PROMPT`: its month (None if it named none), or why it
    could not be asked."""

    month: date | None
    answer: str
    failure: str | None = None


def ask_claim(model: str, clock: Clock = time.monotonic) -> Claim:
    """Asks `model`, by its exact ID, for its cutoff, in a lean session with no tools."""
    argv = command(model, CLAIM_EFFORT, prompt=CLAIM_PROMPT, tools=())
    with tempfile.TemporaryDirectory(prefix="stockpicker-claim-") as scratch:
        result = run_session(argv, Path(scratch), CLAIM_TIMEOUT, _same(model), clock)
    if result.outcome is not Outcome.OK:
        why = result.refusal or f"the session ended: {result.outcome.value}"
        return Claim(None, "", why)
    answer = _answer(result.events)
    return Claim(claimed_month(answer), answer)


def _same(model: str) -> Callable[[str], str | None]:
    def guard(reported: str) -> str | None:
        return None if reported == model else f"asked {model}, but {reported} answered"

    return guard


def _answer(events: list[dict[str, Any]]) -> str:
    results = [e for e in events if e.get("type") == "result"]
    text = results[-1].get("result") if results else None
    return text if isinstance(text, str) else ""


def cached_claim(data: DataDir, model: str) -> date | None:
    """The claimed cutoff month cached for `model`, or None."""
    directory = data.root / CLAIMS
    for path in sorted(directory.glob("*.jsonl")) if directory.is_dir() else ():
        for line, record in enumerate(read_jsonl(path), start=1):
            if record.get("schema") == SCHEMA and record.get("model") == model:
                try:
                    return parse_month(str(record["claimed"]))
                except (KeyError, ValueError) as error:
                    raise FiledError(
                        f"{CLAIMS}/{path.name}:{line}: not a claim: {error}"
                    ) from error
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


def claim_for(data: DataDir, model: str, at: datetime, ask: Asker = ask_claim) -> Claim:
    """`model`'s claimed cutoff: from the cache, or asked and cached, filed under `at`."""
    with _claims_lock(data):
        cached = cached_claim(data, model)
        if cached is not None:
            return Claim(cached, "")
        claim = ask(model)
        if claim.month is not None:
            record = {
                "schema": SCHEMA,
                "model": model,
                "claimed": format_month(claim.month),
                "answer": claim.answer,
            }
            file_record(data, CLAIMS, at, record)
        return claim


@dataclass(frozen=True)
class CutoffGuard:
    """The `Guard` for sessions at `instant`: the table, then the model's claim. A claim
    that could not be had refuses every later session this guard judges, unasked."""

    data: DataDir
    instant: datetime
    table: CutoffTable = field(default_factory=load_table)
    ask: Asker = ask_claim
    _unclaimed: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    _claiming: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False)

    def __call__(self, model: str) -> str | None:
        found = refusal(model, self.instant, self.table)
        if found is not None:
            return found
        with self._claiming:
            return self._claimed(model)

    def _claimed(self, model: str) -> str | None:
        """The claim's verdict; the caller holds `_claiming`, so sessions this guard
        judges at once wait for one question."""
        if model in self._unclaimed:
            return self._unclaimed[model]
        claim = claim_for(self.data, model, self.instant, self.ask)
        if claim.month is not None:
            return refusal(model, self.instant, self.table, claim.month)
        if claim.failure is not None:
            why = f"could not ask the model {model} for its cutoff: {claim.failure}"
        else:
            answer = claim.answer[:ANSWER_KEPT]
            why = f"the model {model} named no cutoff month as YYYY-MM: {answer!r}"
        self._unclaimed[model] = why
        return why
