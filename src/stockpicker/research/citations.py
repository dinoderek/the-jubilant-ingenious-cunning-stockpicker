"""Items, citations and the mechanical check of a research product.

A product is Markdown: a `#` title, then `##` sections. Under a section, each
bullet (`- `, `* ` or `1. `) or table row is one item, and so is each
paragraph of other text; indented lines continue the item above. A deeper
heading and a table's rule line are not items. A line reading `Nothing
material.`, bulleted or not, says the section has nothing to report and is
not an item.

Every item cites its source with a tag, and every tag in an item must pass:

    [source: <kind> <date> <url>]

`kind` is a source kind (`stockpicker.universe.definition.SOURCE_KINDS`);
`date` is the publication date shown on the source, `YYYY-MM-DD`, or an
instant `YYYY-MM-DDTHH:MMZ` in UTC; `url` is the page, `http(s)://`. A date
alone counts as published at the end of its UTC day, so a source dated the
cutoff's own day needs its time.

`check` keeps an item only if it has a tag and each of its tags names a URL,
an allowed kind, and a date at or before the cutoff; it drops every other
item with the first failing tag's reason, and keeps the rest intact. A kept
item's source is its last tag.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from stockpicker.core.timeutil import format_instant

NOTHING = "Nothing material."
_NOTHING = re.compile(r"(?:[-*] )?nothing material\.?", re.IGNORECASE)
_BULLET = re.compile(r"(?:[-*]|\d+\.) |\|")
_SKIPPED = re.compile(r"#+ .*|\|?[\s:|-]*-[\s:|-]*\|?")
"""A deeper heading, or a table's rule line."""
_TAG = re.compile(r"\[source:([^\]]*)\]", re.IGNORECASE)
_URL = re.compile(r"https?://\S+")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z)?")

NO_SOURCE = "no source"
NO_URL = "the source has no URL"
NO_KIND = "the source names no kind"
UNDATED = "the source is undated"


@dataclass(frozen=True)
class Source:
    """A cited source: its kind, its publication date as written, and its URL."""

    kind: str
    published: str
    url: str

    @property
    def day(self) -> date:
        """The day it was published."""
        return date.fromisoformat(self.published[:10])

    @property
    def latest(self) -> datetime:
        """The latest instant it may have been published: its time, or the end of its day."""
        if len(self.published) == len("YYYY-MM-DD"):
            return datetime.combine(self.day, datetime.min.time(), UTC) + timedelta(days=1)
        return datetime.fromisoformat(self.published.replace("Z", "+00:00"))

    def to_data(self) -> dict[str, str]:
        """As record data."""
        return {"kind": self.kind, "published": self.published, "url": self.url}


@dataclass(frozen=True)
class Item:
    """One item as written: the section it is under, and its text."""

    section: str
    text: str


@dataclass(frozen=True)
class Kept:
    """An item that passed the check, with its source."""

    item: Item
    source: Source


@dataclass(frozen=True)
class Drop:
    """An item the check dropped, and why."""

    item: Item
    reason: str

    def to_data(self) -> dict[str, str]:
        """As record data."""
        return {"section": self.item.section, "text": self.item.text, "reason": self.reason}


@dataclass(frozen=True)
class Section:
    """One `##` section: its heading and its body lines."""

    heading: str
    lines: tuple[str, ...]

    def items(self) -> list[Item]:
        """The section's items, in order."""
        items: list[list[str]] = []
        previous = ""
        for line in self.lines:
            text = line.rstrip()
            if not text.strip() or _NOTHING.fullmatch(text.strip()):
                previous = ""
                continue
            if _SKIPPED.fullmatch(text.strip()):
                previous = ""
                continue
            wrapped = bool(previous) and not _BULLET.match(text)
            if items and (text[0].isspace() or wrapped):
                items[-1].append(text)
            else:
                items.append([text])
            previous = text
        return [Item(self.heading, "\n".join(lines)) for lines in items]


def sections(text: str) -> list[Section]:
    """The `##` sections of a product, in order; what comes before the first is not one."""
    found: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            found.append((line[3:].strip(), []))
        elif found:
            found[-1][1].append(line)
    return [Section(heading, tuple(lines)) for heading, lines in found]


def cite(item: Item, allowed: Sequence[str], cutoff: datetime) -> Source | str:
    """The item's source, its last tag, if every tag passes the check; else why the item
    is dropped."""
    tags = _TAG.findall(item.text)
    if not tags:
        return NO_SOURCE
    verdicts = [_tag(tag, allowed, cutoff) for tag in tags]
    failed = [verdict for verdict in verdicts if isinstance(verdict, str)]
    return failed[0] if failed else verdicts[-1]


def _tag(tag: str, allowed: Sequence[str], cutoff: datetime) -> Source | str:
    """One tag's source if it passes, else why it fails."""
    fields = [field.rstrip(",;") for field in tag.split()]
    url = next((f for f in fields if _URL.fullmatch(f)), None)
    if url is None:
        return NO_URL
    published = next((f for f in fields if _DATE.fullmatch(f)), None)
    rest = [f for f in fields if f not in (url, published)]
    if not rest:
        return NO_KIND
    kind = rest[0].lower()
    if kind not in allowed:
        return f"the source kind {rest[0]!r} is not allowed"
    if published is None:
        return UNDATED
    try:
        source = Source(kind, published, url)
        latest = source.latest
    except ValueError:
        return f"the source date {published!r} is not a date"
    if latest > cutoff:
        return f"the source is dated {published}, after the cutoff {format_instant(cutoff)}"
    return source


@dataclass(frozen=True)
class Checked:
    """A product after the check: each section's kept items, and the drops."""

    kept: tuple[tuple[str, tuple[Kept, ...]], ...]
    drops: tuple[Drop, ...]

    def items(self, heading: str) -> tuple[Kept, ...]:
        """The kept items under a heading."""
        return next((items for name, items in self.kept if name == heading), ())

    def sections_data(self) -> list[dict[str, Any]]:
        """The kept items, as record data."""
        return [
            {
                "heading": heading,
                "items": [{"text": k.item.text, "source": k.source.to_data()} for k in items],
            }
            for heading, items in self.kept
        ]


def check(
    found: Iterable[Section], headings: Sequence[str], allowed: Sequence[str], cutoff: datetime
) -> Checked:
    """Checks the items under each of `headings`; other sections are not looked at."""
    by_heading = {section.heading: section for section in found}
    kept: list[tuple[str, tuple[Kept, ...]]] = []
    drops: list[Drop] = []
    for heading in headings:
        section = by_heading.get(heading)
        passed: list[Kept] = []
        for item in section.items() if section is not None else []:
            verdict = cite(item, allowed, cutoff)
            if isinstance(verdict, Source):
                passed.append(Kept(item, verdict))
            else:
                drops.append(Drop(item, verdict))
        kept.append((heading, tuple(passed)))
    return Checked(tuple(kept), tuple(drops))
