"""A picker's inputs from a package: its prices and research, and nothing else.

`load_inputs` reads a package's price set and research set and renders what a picker
reads: the `prices/` files (`stockpicker.pickers.pricefiles`) and the `research/` files,
as a `Research`, and the last closes as a `PriceSnapshot` for the pickers that price
by them. The result is a function of the package alone: two runs at one package, with
whatever portfolios and notes, are served the same bytes. No fill price is read, so none
can reach a picker.

A symbol the research set withholds, a member none of whose company files met the bar, is left
out of every file and of `symbols`, and so is every research gap that concerns it.
`symbols` holds the rest of the price set's symbols, the held ones included: a run may
sell a dropped symbol it holds, though it is no longer researched.

The `research/` files, flat, each headed by the instant it was assembled for:

    contents.md                  the index: each file, what it is, the instant it
                                 was assembled for and its age at the package's
                                 instant, newest first, then the gaps
    market-<stamp>.md            the market feed assembled for a tick
    <SYMBOL>-feed-<stamp>.md     a symbol's ticker feed assembled for a tick
    <SYMBOL>.md                  a symbol's current company file

`<stamp>` is the tick's instant as `YYYYMMDDTHHMMSSZ`. A feed or file that was not served
is a gap in the index, with its product, subject, instant and outcome.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from stockpicker.collector.package import Package, PackageError
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_duration, format_instant
from stockpicker.core.types import Bar, PriceSnapshot, Symbol
from stockpicker.data.priceset import PriceBar, PriceSet, find_price_set
from stockpicker.pickers.interface import Research
from stockpicker.pickers.pricefiles import render_prices
from stockpicker.research.outputs import read_output
from stockpicker.research.researchset import ResearchSet, find_research_set

CONTENTS = "contents.md"
_HEAD = """\
# Research for the tick at {instant}

Each file is headed by the instant it was assembled for. Ages are measured from
this tick's instant, and nothing here was assembled for a later one.

| File | What | Assembled for | Age |
| --- | --- | --- | --- |
"""


@dataclass(frozen=True)
class PackageInputs:
    """What a package serves a picker."""

    package: Package
    symbols: tuple[Symbol, ...]
    prices: PriceSnapshot
    research: Research


def load_inputs(data: DataDir, package: Package) -> PackageInputs:
    """The inputs a package serves; raises PackageError if one of its records is missing
    or is not the one the package names."""
    prices = find_price_set(data, package.universe, package.instant)
    research = find_research_set(data, package.universe, package.instant, package.settings)
    if prices is None or prices.id != package.price_set:
        raise PackageError(
            f"{package.pointer}: the package's price set {package.price_set} is gone"
        )
    if research is None or research.id != package.research_set:
        raise PackageError(
            f"{package.pointer}: the package's research set {package.research_set} is gone"
        )
    symbols = tuple(s for s in package.symbols if s not in research.withheld)
    bars = {s: _bars(s, prices) for s in symbols}
    closes = {s: found[-1].close for s, found in bars.items() if found}
    served = Research(_research_files(data, package, research), render_prices(symbols, bars))
    return PackageInputs(package, symbols, PriceSnapshot(package.instant, closes), served)


def _bars(symbol: Symbol, prices: PriceSet) -> list[Bar]:
    """The symbol's served bars as `Bar`s: the set stores no fetch time, so each is
    taken as fetched when its session closed."""
    return [_bar(symbol, bar) for bar in prices.bars.get(symbol, ())]


def _bar(symbol: Symbol, bar: PriceBar) -> Bar:
    return Bar(
        symbol, bar.event_time, bar.event_time, bar.open, bar.high, bar.low, bar.close, bar.volume
    )


def _research_files(data: DataDir, package: Package, research: ResearchSet) -> dict[str, str]:
    files: dict[str, str] = {}
    rows: list[str] = []
    for feed in research.feeds:
        stamp = _stamp(feed.instant)
        if feed.market is not None:
            name = f"market-{stamp}.md"
            files[name] = read_output(data, feed.market).render()
            rows.append(_row(name, "market feed", feed.instant, package.instant))
        for symbol, pointer in sorted(feed.tickers.items()):
            name = f"{symbol}-feed-{stamp}.md"
            files[name] = read_output(data, pointer).render()
            rows.append(_row(name, f"{symbol} ticker feed", feed.instant, package.instant))
    for symbol, pointer in sorted(research.company_files.items()):
        output = read_output(data, pointer)
        files[f"{symbol}.md"] = output.render()
        rows.append(_row(f"{symbol}.md", f"{symbol} company file", output.instant, package.instant))
    withheld = set(research.withheld)
    gaps = [
        f"- {g.product} for {g.subject}, assembled for {format_instant(g.instant)}: {g.outcome}"
        for g in research.gaps
        if g.subject not in withheld
    ]
    text = _HEAD.format(instant=format_instant(package.instant)) + "\n".join(rows) + "\n"
    if gaps:
        text += "\n## Gaps\n\nNothing could be served for these:\n\n" + "\n".join(gaps) + "\n"
    return {CONTENTS: text, **files}


def _row(name: str, what: str, assembled: datetime, instant: datetime) -> str:
    age = format_duration(instant - assembled)
    return f"| `{name}` | {what} | {format_instant(assembled)} | {age} |"


def _stamp(instant: datetime) -> str:
    return format_instant(instant).replace("-", "").replace(":", "")
