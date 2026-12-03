"""Dossiers: research a researcher session wrote, stored immutably in `dossiers/`.

A dossier is one subject's research: a universe symbol's, or the market
overview's (`MARKET`). Its record is one JSON line, filed in the partition of
the instant it was created (`stockpicker.ledger.transcripts`). Schema 1:

    schema      1
    subject     a ticker symbol, or `market`
    created     the instant it was stored
    researcher  what wrote it: {prompt_version, model, effort}
    text        the dossier: Markdown filling the researcher's template

A dossier is never changed; a refresh files a new one. Its ID is its pointer,
`dossiers/<partition file>:<line>`. A subject's dossier as of an instant T is
the latest one its researcher created at or before T: one created after T is
never served at T.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.records import read_jsonl
from stockpicker.core.timeutil import format_instant, parse_instant
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.transcripts import DOSSIERS, file_record, read_filed

SCHEMA = 1
MARKET = "market"


@dataclass(frozen=True)
class Researcher:
    """What writes a dossier: the researcher prompt's version, the model and its effort."""

    prompt_version: int
    model: str
    effort: str

    def to_data(self) -> dict[str, Any]:
        """As record data."""
        return {"prompt_version": self.prompt_version, "model": self.model, "effort": self.effort}


@dataclass(frozen=True)
class Dossier:
    """A stored dossier and its pointer."""

    pointer: str
    subject: str
    created: datetime
    researcher: Mapping[str, Any]
    text: str


def store_dossier(
    data: DataDir, subject: str, created: datetime, researcher: Researcher, text: str
) -> Dossier:
    """Files a new dossier, created at `created`; returns it with its pointer."""
    record = {
        "schema": SCHEMA,
        "subject": subject,
        "created": format_instant(created),
        "researcher": researcher.to_data(),
        "text": text,
    }
    pointer = file_record(data, DOSSIERS, created, record)
    return _dossier(pointer, record)


def read_dossier(data: DataDir, pointer: str) -> Dossier:
    """The dossier a pointer names."""
    return _dossier(pointer, read_filed(data, DOSSIERS, pointer))


def stored_dossiers(data: DataDir) -> list[Dossier]:
    """Every stored dossier, in filing order."""
    directory = data.root / DOSSIERS
    if not directory.is_dir():
        return []
    found: list[Dossier] = []
    for path in sorted(directory.glob("*.jsonl")):
        for line, record in enumerate(read_jsonl(path), start=1):
            found.append(_dossier(f"{DOSSIERS}/{path.name}:{line}", record))
    return found


def latest(
    dossiers: Iterable[Dossier], subjects: Sequence[str], researcher: Researcher, at: datetime
) -> dict[str, Dossier]:
    """Each subject's latest dossier by `researcher` created at or before `at`; a subject
    with none is left out."""
    wanted = researcher.to_data()
    found: dict[str, Dossier] = {}
    for dossier in dossiers:
        if dossier.subject not in subjects or dossier.researcher != wanted or dossier.created > at:
            continue
        held = found.get(dossier.subject)
        if held is None or dossier.created >= held.created:
            found[dossier.subject] = dossier
    return found


def _dossier(pointer: str, record: Mapping[str, Any]) -> Dossier:
    try:
        if record["schema"] != SCHEMA:
            raise ValueError(f"unknown dossier schema {record['schema']!r}")
        researcher = record["researcher"]
        text = record["text"]
        if not isinstance(researcher, Mapping) or not isinstance(text, str):
            raise TypeError("researcher must be an object and text a string")
        created = parse_instant(str(record["created"]))
        return Dossier(pointer, str(record["subject"]), created, dict(researcher), text)
    except (KeyError, TypeError, ValueError) as error:
        raise LedgerError(f"{pointer}: not a dossier: {error}") from error
