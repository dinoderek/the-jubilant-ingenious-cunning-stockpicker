"""Research outputs: each research product a tick produced, stored immutably in `research/`.

One record per product and subject at a tick, filed once in the partition of
the tick's instant and keyed by the universe, the instant, the window's
start, the product, the subject and the product's settings (`OutputKey`), so
a repeat finds it and runs no session. A product the usage limit stopped,
before its first session, in one, or before a retry it had left, stores no
output, so a later collection runs it; the transcripts of its sessions are
kept. Schema 7. A schema 6 record, which lacks `disagreements`, the rounds'
`sampled`, the verdicts' `agreement` and the reviewer's `sample_one_in`, still
loads, as does a schema 5 one, which also lacks the rounds' and verdicts'
`verified`, a schema 4 one, which also lacks `evidence`,
`verdicts` and the rounds' `recorded`, `on_record` and `fetched`, a schema 3
one, which also lacks `company_file`, and a schema 2 one, which also lacks the
budget settings and each session's `searches` and `fetches`:

    schema       7
    universe     the universe's name
    universe_id  the resolved universe's ID
    instant      the cutoff the product was assembled for
    since        the previous cutoff, where the window the session was asked
                 about starts
    product      `market_feed`, `ticker_feed` or `company_file`
    subject      `market` for the market feed, else the symbol
    settings     {prompt_version, review_version, provider, model, effort, max_searches,
                 max_fetches, max_turns, sources,
                 reviewer: {provider, model, effort, sample_one_in}};
                 absent providers mean Claude
    outcome      `saved`; `failed`, with no output that passed the structure check, or
                 no review; `refused` by the cutoff guard; or `rejected`, having lost
                 more than half its items twice
    error        why it was not saved; null when saved
    text         the product as the last session wrote it; null unless saved or rejected
    sections     each item section in order: {heading, items: [{text, source}]}, the
                 items the mechanical check and the reviewer kept, a source as {kind,
                 published, url}; empty unless saved
    drops        each dropped item of the last round: {section, text, reason}
    rounds       each round that wrote a product: {items, dropped, reviewed, recorded,
                 verified, on_record, fetched, sampled}: the items it wrote, those
                 dropped, and
                 those the reviewer judged; of those, the ones given a record of their
                 source, the ones given it as verified by an earlier review
                 (`stockpicker.research.verified`), the ones whose source it checked
                 on the record alone or by a fetch, and the ones sampled
                 (`stockpicker.research.sample`)
    evidence     what the last round's researcher session, the one that wrote the
                 product, fetched: [{url, prompt, text}], one per URL, what the fetch
                 was asked and the fetch tool's result, capped
                 (`stockpicker.research.evidence`); empty if it wrote none
    verdicts     the reviewer's verdict on each item of the last round, in item order:
                 {section, kind, published, url, source, checked, verdict, agreement,
                 verified}:
                 `source` `confirmed` or `unconfirmed`; `checked` `record`, `fetch`, or
                 `verified` if taken as an earlier review confirmed it; `verdict` `keep`
                 or `drop`; `agreement` of a sampled item, `agrees`, `disagrees` or
                 `unknown`, else null; `verified` the instant of that earlier review if
                 the item was given it, else null; empty if no reviewer gave one
    disagreements  each sampled item, of any round, whose page disagreed with its
                 evidence: {round, section, text, kind, published, url, record,
                 verified, difference, source, verdict}: `record` the fetch result it
                 came with, or `verified` the instant it was taken as verified at, the
                 other null; `difference` the reviewer's sentence on what differs
    flag         a ticker feed's flag, {update, reason}; else null
    company_file a ticker feed: the pointer of the company file its researcher was
                 given, whatever the outcome; null if the symbol had none, and for
                 another product
    trigger      a company file: why it was written; else null
    bar          a company file: why it is below the minimum bar at its own instant,
                 empty when it meets it; else null
    sessions     each session, researcher's and reviewer's, in order: {purpose, round,
                 model, outcome, exit, duration_ms, tokens, searches, fetches, problems,
                 transcript}: `searches` and `fetches` count the web searches and
                 fetches it made, whatever its budget; a transcript is as the picker's,
                 filed under the instant

A symbol's current company file as of an instant is its newest saved version
assembled at or before it (`current_company_file`); a newer version supersedes
it, and none expires. `met_bar` says whether a saved version met the bar. A
ticker feed is given the newest assembled strictly before its cutoff
(`company_file_before`), so the file written at its own tick never counts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.config import CLAUDE
from stockpicker.core.datadir import DataDir
from stockpicker.core.index import current_index
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.filed import (
    RESEARCH,
    FiledRecord,
    Match,
    file_once,
    find_all,
    find_filed,
    read_filed,
)
from stockpicker.research.citations import NOTHING, Source
from stockpicker.research.products import PRODUCTS, Flag

SCHEMA = 7
READABLE = (2, 3, 4, 5, 6, SCHEMA)
SAVED, FAILED, REFUSED, REJECTED = "saved", "failed", "refused", "rejected"
NOTHING_KEPT = "Nothing kept: no item cited an allowed source dated by the cutoff."
_COMPANY_FILES = """
SELECT partition, line, body FROM records
WHERE kind = 'research' AND json_extract(body, '$.product') = 'company_file'
AND json_extract(body, '$.universe') = ? AND json_extract(body, '$.subject') = ?
AND json_extract(body, '$.outcome') = 'saved'
ORDER BY partition, line
"""


@dataclass(frozen=True)
class OutputKey:
    """What an output is filed under, and found by."""

    universe: str
    instant: datetime
    since: datetime
    product: str
    subject: str
    settings: Mapping[str, Any]

    def head(self) -> dict[str, Any]:
        """The key's fields, as record data."""
        return {
            "universe": self.universe,
            "instant": format_instant(self.instant),
            "since": format_instant(self.since),
            "product": self.product,
            "subject": self.subject,
            "settings": dict(self.settings),
        }

    def match(self) -> Match:
        """Accepts the record filed under this key."""
        wanted = self.head()
        settings = _settings_identity(wanted.pop("settings"))

        def match(record: Mapping[str, Any]) -> bool:
            if any(record.get(field) != value for field, value in wanted.items()):
                return False
            stored = record.get("settings")
            return isinstance(stored, Mapping) and _settings_identity(stored) == settings

        return match


def _without_default_provider(settings: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in settings.items() if (key, value) != ("provider", CLAUDE)}


def _settings_identity(settings: Mapping[str, Any]) -> dict[str, Any]:
    canonical = _without_default_provider(settings)
    reviewer = canonical.get("reviewer")
    if isinstance(reviewer, Mapping):
        canonical["reviewer"] = _without_default_provider(reviewer)
    return canonical


@dataclass(frozen=True)
class Output:
    """A stored output and its pointer."""

    pointer: str
    record: Mapping[str, Any]

    @property
    def instant(self) -> datetime:
        """The cutoff it was assembled for."""
        return parse_instant(str(self.record["instant"]))

    @property
    def saved(self) -> bool:
        """Whether it holds a product."""
        return bool(self.record["outcome"] == SAVED)

    def flag(self) -> Flag | None:
        """A ticker feed's flag; None for another product, or one not saved."""
        flag = self.record.get("flag")
        if not isinstance(flag, Mapping):
            return None
        reason = flag.get("reason")
        return Flag(bool(flag["update"]), None if reason is None else str(reason))

    def cited(self) -> dict[str, tuple[Source, ...]]:
        """Each item section's kept sources, by heading."""
        return {
            str(section["heading"]): tuple(
                Source(**{k: str(v) for k, v in item["source"].items()})
                for item in section["items"]
            )
            for section in self.record["sections"]
        }

    def render(self) -> str:
        """The product as served: its title, the instant it was assembled for, and each
        section's kept items."""
        product = PRODUCTS[str(self.record["product"])]
        title = product.headings(str(self.record["subject"]))[0]
        parts = [title, f"Assembled for {self.record['instant']}."]
        for section in self.record["sections"]:
            heading = str(section["heading"])
            parts += [f"## {heading}", self.body(heading)]
        return "\n\n".join(parts) + "\n"

    def body(self, heading: str) -> str:
        """A section's body as served: its kept items, or that none was kept or there is
        nothing material."""
        items = [
            str(item["text"])
            for section in self.record["sections"]
            if section["heading"] == heading
            for item in section["items"]
        ]
        if items:
            return "\n".join(items)
        dropped = any(d["section"] == heading for d in self.record["drops"])
        return NOTHING_KEPT if dropped else NOTHING


def find_output(data: DataDir, key: OutputKey) -> Output | None:
    """The output filed under a key, if there is one."""
    found = find_filed(data, RESEARCH, key.instant, key.match())
    return None if found is None else _output(found)


def find_outputs(data: DataDir, universe: str, instant: datetime) -> list[Output]:
    """Every output of a universe filed for an instant, in filing order."""
    stamp = format_instant(instant)

    def match(record: Mapping[str, Any]) -> bool:
        return record.get("universe") == universe and record.get("instant") == stamp

    return [_output(found) for found in find_all(data, RESEARCH, instant, match)]


def read_output(data: DataDir, pointer: str) -> Output:
    """The output a pointer names."""
    return _output(FiledRecord(pointer, read_filed(data, RESEARCH, pointer)))


def file_output(data: DataDir, key: OutputKey, record: Mapping[str, Any]) -> Output:
    """Files an output under its key, unless one is there; returns the one filed."""
    full = {"schema": SCHEMA, **key.head(), **record}
    return _output(file_once(data, RESEARCH, key.instant, full, key.match()))


def current_company_file(
    data: DataDir, universe: str, subject: str, instant: datetime
) -> Output | None:
    """The symbol's newest saved company file assembled at or before the instant; of two
    at one instant, the one filed last."""
    found = company_files(data, universe, subject, instant)
    return found[-1] if found else None


def company_file_before(
    data: DataDir, universe: str, subject: str, instant: datetime
) -> Output | None:
    """The symbol's newest saved company file assembled strictly before the instant."""
    found = company_files(data, universe, subject, instant)
    return next((output for output in reversed(found) if output.instant < instant), None)


def company_files(data: DataDir, universe: str, subject: str, instant: datetime) -> list[Output]:
    """The symbol's saved company files assembled at or before the instant, oldest first;
    of two at one instant, the one filed last comes last."""
    connection = sqlite3.connect(current_index(data))
    try:
        rows = connection.execute(_COMPANY_FILES, (universe, subject)).fetchall()
    finally:
        connection.close()
    found: list[Output] = []
    for partition, line, body in rows:
        name = data.partition_file(RESEARCH, int(partition)).name
        output = _output(FiledRecord(f"{RESEARCH}/{name}:{line}", json.loads(body)))
        if output.instant <= instant:
            found.append(output)
    return sorted(found, key=lambda output: output.instant)


def met_bar(output: Output) -> bool:
    """Whether a saved company file met the minimum bar at its own instant."""
    bar = output.record["bar"]
    return isinstance(bar, list) and not bar


def _output(filed: FiledRecord) -> Output:
    record = filed.record
    try:
        if record["schema"] not in READABLE:
            raise ValueError(f"unknown research schema {record['schema']!r}")
        if record["product"] not in PRODUCTS:
            raise ValueError(f"unknown product {record['product']!r}")
        parse_instant(str(record["instant"]))
        output = Output(filed.pointer, record)
        output.cited()
    except (KeyError, TypeError, ValueError) as error:
        raise LedgerError(f"{filed.pointer}: not a research output: {error}") from error
    return output
