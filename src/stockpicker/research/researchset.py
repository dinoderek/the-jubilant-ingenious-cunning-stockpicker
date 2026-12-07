"""Research sets: the reviewed research a tick serves, saved once.

A research set is what every picker at a universe's instant is served.
`build_research_set` gathers, from the research outputs
(`stockpicker.research.outputs`) of the resolved universe's symbols:

- this tick's market feed and ticker feeds, and those of the earlier ticks the
  caller names, the `feed_lookback` latest of them: the previous ticks' instants,
  newest first, which the caller takes from the universe's cadence, so a set never
  depends on which ticks happen to have been collected;
- each symbol's current company file as of the instant, once one of its versions has
  met the minimum bar.

A feed of an earlier tick is the newest saved one filed for that instant, whatever
settings wrote it. Only the universe's symbols are covered: a symbol dropped since
gets prices, not research. A symbol none of whose company files has met the bar is
withheld: it is listed in `withheld` with none of its research served, until one has.
Once one has, its newest file is served even below the bar, until it is rewritten. Every
output that holds nothing to serve at a tick the set covers is a gap, whether it
failed, was refused by the cutoff guard, was rejected for losing more than half its
items, or was never filed; every other picker sees the same gap. Every item the
checks dropped from an output served is recorded too.

The set is immutable: a universe, instant and research settings already saved
return the saved record and write nothing, even if outputs have been filed since.
Its ID is `content_id` of the universe's name over the universe ID, the instant, the
settings' digest and what it serves (each served output's text). Schema 1, one record
in `researchsets/`, filed in the partition of its instant:

    schema         1
    universe       the universe's name
    universe_id    the resolved universe's ID
    instant        the cutoff
    settings       `ResearchSettings.digest` of the universe's research settings
    id             the set's ID
    ticks          the instants whose feeds it covers, newest first
    feeds          per tick, newest first: {instant, market, tickers}, the market
                   feed's pointer or null, and a pointer per served symbol
    company_files  a pointer per served symbol
    withheld       the symbols no company file of which has met the bar, sorted
    gaps           each output with nothing to serve: {instant, product, subject,
                   outcome, reason, output}; `outcome` is the output's, or `missing`,
                   and `output` its pointer, or null if none was filed
    drops          each item dropped from an output served: {instant, product,
                   subject, section, text, reason}

A pointer names a research output; `stockpicker.research.outputs.read_output` reads it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import content_id, digest
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Symbol, parse_symbol
from stockpicker.ledger.filed import RESEARCH_SETS, FiledRecord, Match, file_once, find_filed
from stockpicker.research.outputs import (
    Output,
    company_files,
    find_outputs,
    met_bar,
)
from stockpicker.research.products import COMPANY_FILE, MARKET, MARKET_FEED, TICKER_FEED
from stockpicker.universe.builder import ResolvedUniverse
from stockpicker.universe.definition import ResearchSettings

SCHEMA = 1
MISSING = "missing"
NOT_FILED = "no output was filed for it at that tick"


class ResearchSetError(Exception):
    """A stored research set that is not what it should be, or one that cannot be built."""


@dataclass(frozen=True)
class TickFeeds:
    """One tick's served feeds: the market feed's pointer, and each served symbol's."""

    instant: datetime
    market: str | None
    tickers: Mapping[Symbol, str]


@dataclass(frozen=True)
class Gap:
    """An output with nothing to serve, and why."""

    instant: datetime
    product: str
    subject: str
    outcome: str
    reason: str
    output: str | None = None
    """The pointer to the output that holds nothing to serve, with its drops and why; None
    when none was filed."""


@dataclass(frozen=True)
class Dropped:
    """An item dropped from an output the set serves, and why."""

    instant: datetime
    product: str
    subject: str
    section: str
    text: str
    reason: str


@dataclass(frozen=True)
class ResearchSet:
    """A saved research set."""

    pointer: str
    universe: str
    universe_id: str
    instant: datetime
    settings: str
    id: str
    ticks: tuple[datetime, ...]
    feeds: tuple[TickFeeds, ...]
    company_files: Mapping[Symbol, str]
    withheld: tuple[Symbol, ...]
    gaps: tuple[Gap, ...]
    drops: tuple[Dropped, ...]


def build_research_set(
    data: DataDir,
    universe: ResolvedUniverse,
    settings: ResearchSettings,
    earlier: Sequence[datetime],
) -> ResearchSet:
    """The saved research set for the universe at its instant under the settings, saving
    it first if new. `earlier` is the previous ticks' instants, newest first; the set
    covers the `settings.feed_lookback` latest. Raises ResearchSetError if one is not
    before the instant, or they are not newest first."""
    wanted = settings.digest()
    found = find_research_set(data, universe.universe, universe.instant, wanted)
    if found is not None:
        return found
    ticks = _ticks(universe.instant, earlier, settings.feed_lookback)
    record = _gather(data, universe, ticks, wanted)
    filed = file_once(
        data,
        RESEARCH_SETS,
        universe.instant,
        record,
        _match(universe.universe, universe.instant, wanted),
    )
    return _research_set(filed)


def find_research_set(
    data: DataDir, universe: str, instant: datetime, settings: str
) -> ResearchSet | None:
    """The saved research set for a universe at an instant under settings with this
    digest, if there is one."""
    found = find_filed(
        data, RESEARCH_SETS, require_utc(instant, "instant"), _match(universe, instant, settings)
    )
    return None if found is None else _research_set(found)


def _ticks(instant: datetime, earlier: Sequence[datetime], lookback: int) -> list[datetime]:
    """The instants the set covers: this tick, then the latest `lookback` earlier ones."""
    chosen = [require_utc(at, "earlier tick") for at in earlier[:lookback]]
    line = [instant, *chosen]
    if any(newer <= older for newer, older in pairwise(line)):
        raise ResearchSetError("the earlier ticks must be before the instant, newest first")
    return line


@dataclass
class _Gathered:
    feeds: list[dict[str, Any]]
    served: list[dict[str, Any]]
    gaps: list[dict[str, Any]]
    drops: list[dict[str, Any]]

    def serve(self, output: Output) -> str:
        """Notes an output as served, with its drops; returns its pointer."""
        record = output.record
        self.served.append(_entry(output, {"digest": digest(output.render().encode("utf-8"))}))
        self.drops += [_entry(output, dict(d)) for d in record["drops"]]
        return output.pointer

    def gap(self, instant: datetime, product: str, subject: str, found: Output | None) -> None:
        """Notes an output with nothing to serve."""
        outcome = MISSING if found is None else str(found.record["outcome"])
        reason = NOT_FILED if found is None else str(found.record["error"])
        self.gaps.append(
            {
                "instant": format_instant(instant),
                "product": product,
                "subject": subject,
                "outcome": outcome,
                "reason": reason,
                "output": None if found is None else found.pointer,
            }
        )


def _entry(output: Output, extra: Mapping[str, Any]) -> dict[str, Any]:
    record = output.record
    head = {"instant": record["instant"], "product": record["product"]}
    return {**head, "subject": record["subject"], **extra}


def _gather(
    data: DataDir, universe: ResolvedUniverse, ticks: Sequence[datetime], settings: str
) -> dict[str, Any]:
    files: dict[Symbol, Output] = {}
    for symbol in universe.symbols:
        found = company_files(data, universe.universe, symbol, universe.instant)
        if any(met_bar(output) for output in found):
            files[symbol] = found[-1]
    withheld = [s for s in universe.symbols if s not in files]
    served = [s for s in universe.symbols if s in files]
    gathered = _Gathered([], [], [], [])
    for at in ticks:
        gathered.feeds.append(_feeds(data, universe.universe, at, served, gathered))
    _company_gaps(data, universe, gathered)
    pointers = {symbol: gathered.serve(output) for symbol, output in files.items()}
    stamp = format_instant(universe.instant)
    content = {
        "served": gathered.served,
        "withheld": withheld,
        "gaps": gathered.gaps,
    }
    return {
        "schema": SCHEMA,
        "universe": universe.universe,
        "universe_id": universe.id,
        "instant": stamp,
        "settings": settings,
        "id": content_id(
            universe.universe,
            {"universe": universe.id, "instant": stamp, "settings": settings, **content},
        ),
        "ticks": [format_instant(at) for at in ticks],
        "feeds": gathered.feeds,
        "company_files": pointers,
        "withheld": withheld,
        "gaps": gathered.gaps,
        "drops": gathered.drops,
    }


def _feeds(
    data: DataDir, universe: str, at: datetime, symbols: Sequence[Symbol], gathered: _Gathered
) -> dict[str, Any]:
    """One tick's feeds: the market feed and each symbol's ticker feed, served when saved
    and a gap when not."""
    outputs = find_outputs(data, universe, at)
    market = _newest(outputs, MARKET_FEED, MARKET)
    row: dict[str, Any] = {
        "instant": format_instant(at),
        "market": _serve_or_gap(gathered, at, MARKET_FEED, MARKET, market),
        "tickers": {},
    }
    for symbol in symbols:
        feed = _newest(outputs, TICKER_FEED, symbol)
        pointer = _serve_or_gap(gathered, at, TICKER_FEED, symbol, feed)
        if pointer is not None:
            row["tickers"][symbol] = pointer
    return row


def _company_gaps(data: DataDir, universe: ResolvedUniverse, gathered: _Gathered) -> None:
    """A gap for each company file written at this tick that has nothing to serve: the
    symbol is served an older file, or withheld."""
    outputs = find_outputs(data, universe.universe, universe.instant)
    for symbol in universe.symbols:
        found = _newest(outputs, COMPANY_FILE, symbol)
        if found is not None and not found.saved:
            gathered.gap(universe.instant, "company_file", symbol, found)


def _serve_or_gap(
    gathered: _Gathered, at: datetime, product: str, subject: str, found: Output | None
) -> str | None:
    if found is not None and found.saved:
        return gathered.serve(found)
    gathered.gap(at, product, subject, found)
    return None


def _newest(outputs: Sequence[Output], product: str, subject: str) -> Output | None:
    """The product's output for the subject among those filed for one instant: the last
    saved one, else the last."""
    matching = [
        o for o in outputs if (o.record["product"], o.record["subject"]) == (product, subject)
    ]
    saved = [o for o in matching if o.saved]
    chosen = saved or matching
    return chosen[-1] if chosen else None


def _match(universe: str, instant: datetime, settings: str) -> Match:
    stamp = format_instant(instant)

    def match(record: Mapping[str, Any]) -> bool:
        return (
            record.get("universe") == universe
            and record.get("instant") == stamp
            and record.get("settings") == settings
        )

    return match


def _research_set(filed: FiledRecord) -> ResearchSet:
    record = filed.record
    try:
        if record["schema"] != SCHEMA:
            raise ValueError(f"unknown research-set schema {record['schema']!r}")
        return ResearchSet(
            pointer=filed.pointer,
            universe=str(record["universe"]),
            universe_id=str(record["universe_id"]),
            instant=parse_instant(str(record["instant"])),
            settings=str(record["settings"]),
            id=str(record["id"]),
            ticks=tuple(parse_instant(str(at)) for at in record["ticks"]),
            feeds=tuple(_tick_feeds(row) for row in record["feeds"]),
            company_files={parse_symbol(s): str(p) for s, p in record["company_files"].items()},
            withheld=tuple(parse_symbol(str(s)) for s in record["withheld"]),
            gaps=tuple(_gap(row) for row in record["gaps"]),
            drops=tuple(_dropped(row) for row in record["drops"]),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ResearchSetError(f"{filed.pointer}: not a research set: {error}") from error


def _tick_feeds(row: Mapping[str, Any]) -> TickFeeds:
    market = row["market"]
    return TickFeeds(
        instant=parse_instant(str(row["instant"])),
        market=None if market is None else str(market),
        tickers={parse_symbol(s): str(p) for s, p in row["tickers"].items()},
    )


def _gap(row: Mapping[str, Any]) -> Gap:
    return Gap(
        parse_instant(str(row["instant"])),
        str(row["product"]),
        str(row["subject"]),
        str(row["outcome"]),
        str(row["reason"]),
        None if row["output"] is None else str(row["output"]),
    )


def _dropped(row: Mapping[str, Any]) -> Dropped:
    return Dropped(
        parse_instant(str(row["instant"])),
        str(row["product"]),
        str(row["subject"]),
        str(row["section"]),
        str(row["text"]),
        str(row["reason"]),
    )
