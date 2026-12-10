"""The verified-source cache: sources an earlier review already confirmed.

A reviewer's verdict on each item records whether it confirmed the item's source
(`stockpicker.research.review`), and each output keeps those verdicts with the
source's URL, date and kind (`stockpicker.research.outputs`). `lookup` finds, for a
review in `Scope`, every source an earlier review confirmed, and the earliest
instant it did, so the reviewer is told the source is verified and does not check it
again. A confirmation counts when it was:

- given by a review of the same universe under the same reviewer settings: the
  review version, and the reviewer's backend, model and effort;
- the source's own verdict, `confirmed`, judged on a record or by a fetch, whatever
  the item's wording verdict; a review that was itself told the source was verified
  confirms nothing new;
- in an output at an earlier instant, or at this instant in an output of one of the
  products `Scope.earlier` names, those of the collection's earlier stages, whatever
  research settings wrote it; never another product of the same stage, so concurrent
  sessions never depend on each other's timing and a replay is repeatable.

A source matches when its URL names the same page (`stockpicker.research.evidence`
`normalise`), and its date as written and its kind are equal.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from stockpicker.core.config import CLAUDE
from stockpicker.core.datadir import DataDir
from stockpicker.core.index import current_index
from stockpicker.core.timeutil import parse_instant
from stockpicker.research.citations import Source
from stockpicker.research.evidence import normalise

_CONFIRMED = """
SELECT json_extract(records.body, '$.instant'), json_extract(records.body, '$.product'),
json_extract(verdict.value, '$.url'), json_extract(verdict.value, '$.published'),
json_extract(verdict.value, '$.kind')
FROM records, json_each(records.body, '$.verdicts') AS verdict
WHERE records.kind = 'research' AND json_extract(records.body, '$.universe') = ?
AND json_extract(records.body, '$.settings.review_version') = ?
AND json_extract(records.body, '$.settings.reviewer.model') = ?
AND json_extract(records.body, '$.settings.reviewer.effort') = ?
AND CASE WHEN json_type(records.body, '$.settings.reviewer.provider') IS NULL THEN ?
    ELSE json_extract(records.body, '$.settings.reviewer.provider') END = ?
AND json_extract(verdict.value, '$.source') = 'confirmed'
AND json_extract(verdict.value, '$.checked') IN ('record', 'fetch')
"""

_Key = tuple[str, str, str]


@dataclass(frozen=True)
class Reviewer:
    """The reviewer settings a confirmation must share: version, model, effort and backend."""

    version: int
    model: str
    effort: str
    backend: str = CLAUDE


@dataclass(frozen=True)
class Scope:
    """A review's universe, instant and reviewer settings, and the products of the
    earlier stages of its collection at that instant."""

    universe: str
    instant: datetime
    reviewer: Reviewer
    earlier: frozenset[str] = frozenset()


class Verified:
    """The sources earlier reviews confirmed, each with the earliest instant one did."""

    def __init__(self, found: Mapping[_Key, datetime] | None = None) -> None:
        self._found = dict(found or {})

    def of(self, source: Source) -> datetime | None:
        """When an earlier review confirmed a cited source; None if none did."""
        return self._found.get(_key(source.url, source.published, source.kind))


def lookup(data: DataDir, scope: Scope) -> Verified:
    """The sources confirmed by the reviews that count for `scope` (module docstring)."""
    reviewer = scope.reviewer
    wanted = (
        scope.universe,
        reviewer.version,
        reviewer.model,
        reviewer.effort,
        CLAUDE,
        reviewer.backend,
    )
    connection = sqlite3.connect(current_index(data))
    try:
        rows = connection.execute(_CONFIRMED, wanted).fetchall()
    finally:
        connection.close()
    found: dict[_Key, datetime] = {}
    for stamp, product, url, published, kind in rows:
        at = parse_instant(str(stamp))
        if at > scope.instant or (at == scope.instant and product not in scope.earlier):
            continue
        key = _key(str(url), str(published), str(kind))
        found[key] = min(at, found.get(key, at))
    return Verified(found)


def _key(url: str, published: str, kind: str) -> _Key:
    return normalise(url), published, kind
