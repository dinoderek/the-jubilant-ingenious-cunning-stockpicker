"""The Claude picker's workspace: a fresh directory of copies, built for one session.

    CLAUDE.md       the fixed protocol (`PROTOCOL`), then the experiment's prompt
    briefing.json   the briefing (`stockpicker.pickers.briefing`)
    notes.md        the notes the run left at its last decision
    prices/         the tick's prices (`stockpicker.pickers.pricefiles`)
    research/       the research served this tick: `contents.md` and the files it names
    orders.json     the output, which the harness reads back with `notes.md`

Everything is written fresh, never linked, so nothing the agent writes reaches
the data directory. A tick whose inputs come from a package (`Research.prices` is set)
serves that package's price and research files as given, under the package protocol
(`PACKAGE_PROTOCOL`), which says orders fill at the next open; the workspace holds no
fill price either way. A repair session's workspace also holds the invalid
`orders.json` it is to fix, and its `CLAUDE.md` lists the validator's problems.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from stockpicker.core.types import PriceSnapshot
from stockpicker.data.store import MarketStore
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Research
from stockpicker.pickers.pricefiles import write_prices

INSTRUCTIONS = "CLAUDE.md"
BRIEFING = "briefing.json"
NOTES = "notes.md"
PRICES = "prices"
RESEARCH = "research"
ORDERS = "orders.json"

_INTRO = """\
# Workspace protocol

You are the stock picker for one run of an experiment, at one tick. Everything
you may use is in this directory, and you have file tools only: read, search
and write. Decide your target portfolio, write `orders.json` and `notes.md`,
then stop. Nothing else you write is read.

## What is here

- `briefing.json`: the time now and when the next tick is due, your cash,
  positions, last fills, performance, and the constraints you trade under.
  Numbers are decimal strings; weights and returns are fractions (0.05 is 5%).
- `notes.md`: the notes you left at your last tick.
"""

_SNAPSHOT_FILES = """\
- `prices/summary.csv`: one row per symbol you may trade: `price` is what an
  order fills at this tick, then statistics over recent bars (one bar per
  trading session): `return_<n>` is the change over the last n bars,
  `volatility_20` the spread of the last 20 one-bar returns, `sma_<n>` the
  mean close of the last n bars, `high_60` and `low_60` the range of the last
  60 bars. A blank means too few bars.
- `prices/<SYMBOL>.csv`: each bar up to now, oldest first, split-adjusted.
- `research/contents.md`: the research fixed for this tick: a market
  overview and a dossier per symbol, each with when it was written and its
  age. The files it names are beside it.
"""

_PACKAGE_FILES = """\
- `prices/summary.csv`: one row per priced symbol, which may include symbols
  outside the briefing's universe, which you cannot trade: `last_close` is the
  close of its latest bar, then statistics over recent bars (one bar per
  trading session): `return_<n>` is the change over the last n bars,
  `volatility_20` the spread of the last 20 one-bar returns, `sma_<n>` the
  mean close of the last n bars, `high_60` and `low_60` the range of the last
  60 bars. A blank means too few bars. Nothing here is later than the
  briefing's `now`.
- `prices/<SYMBOL>.csv`: each bar up to now, oldest first, split-adjusted.
- `research/contents.md`: the research fixed for this tick, listing each file
  with the instant it was assembled for and its age: the market feeds and
  each symbol's ticker feeds of this tick and the latest ones before it, and
  each symbol's company file. The files it names are beside it.
"""

_WRITE = """\

## What to write

`orders.json`, exactly this shape:

```json
{"orders": [{"symbol": "AAPL", "weight": "0.05", "reason": "why"}]}
```

- `weight` is the target fraction of the portfolio's value before this
  tick's trades, a number or a decimal string. A symbol you leave out keeps
  its position; weight 0 sells it all; an empty list holds everything.
- Each symbol at most once, from the briefing's universe, priced in
  `prices/summary.csv`, at no more than the briefing's `max_position_weight`.
- Long only: no negative weights. The weights you name, plus the weights of
  the holdings you leave out, come to at most 1; the rest stays in cash.
  Trades cost `trade_cost_bps` basis points, so leave room for costs.
- `reason` is a short, non-empty reason for that symbol.

"""

_SNAPSHOT_FILLS = """\
Orders fill at once, at the `price` in `prices/summary.csv`. A file of the
wrong shape, or an order that breaks these rules, gets one chance to be
fixed. After that, a file of the wrong shape holds the run this tick, and an
order that breaks a rule is refused while the rest fill.

"""

_PACKAGE_FILLS = """\
Orders fill at the next market open, at opening prices that are not in this
directory: `last_close` is only a guide to where they may be, and a weight is a
fraction of the portfolio's value at the open, before trading. A file of the
wrong shape, or an order that breaks these rules, gets one chance to be
fixed. After that, a file of the wrong shape holds the run this tick, and an
order that breaks a rule is refused while the rest fill. An order for a symbol
with no opening price at the open is refused too.

"""

_NOTES = """\
`notes.md`: your notes for your next tick, replacing these. Keep what you
need to remember; you will see nothing else from this tick.

## The experiment's instructions

"""

PROTOCOL = _INTRO + _SNAPSHOT_FILES + _WRITE + _SNAPSHOT_FILLS + _NOTES
PACKAGE_PROTOCOL = _INTRO + _PACKAGE_FILES + _WRITE + _PACKAGE_FILLS + _NOTES

REPAIR = """
## Fix your orders

Your `orders.json` was not accepted, for these reasons:

{problems}

Write a corrected `orders.json` in this directory (the rejected one is still
here, if there was one), keeping your decision where you
can, and update `notes.md` if your decision changes. This is the only retry.
"""


@dataclass(frozen=True)
class Repair:
    """An invalid `orders.json` to fix (None if there was none), and the validator's
    problems with it."""

    orders: str | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class WorkspaceInputs:
    """What a workspace is built from."""

    prompt: str
    briefing: Briefing
    prices: PriceSnapshot
    notes: str
    store: MarketStore
    research: Research
    repair: Repair | None = None

    @property
    def packaged(self) -> bool:
        """Whether the tick's inputs come from a package."""
        return self.research.prices is not None


def build_workspace(directory: Path, inputs: WorkspaceInputs) -> None:
    """Fills `directory`, which must be empty."""
    if any(directory.iterdir()):
        raise ValueError(f"{directory} is not empty")
    briefing = inputs.briefing
    _write(directory / INSTRUCTIONS, instructions(inputs.prompt, inputs.repair, inputs.packaged))
    _write(directory / BRIEFING, json.dumps(briefing.to_data(), indent=2) + "\n")
    _write(directory / NOTES, inputs.notes)
    if inputs.research.prices is None:
        write_prices(directory / PRICES, inputs.store, briefing.constraints.universe, inputs.prices)
    else:
        _write_files(directory / PRICES, inputs.research.prices, "price")
    _write_files(directory / RESEARCH, inputs.research.files, "research")
    if inputs.repair is not None and inputs.repair.orders is not None:
        _write(directory / ORDERS, inputs.repair.orders)


def instructions(prompt: str, repair: Repair | None = None, packaged: bool = False) -> str:
    """The workspace's `CLAUDE.md`: the protocol (the package's if `packaged`), the prompt,
    and any repair."""
    text = (PACKAGE_PROTOCOL if packaged else PROTOCOL) + prompt.rstrip("\n") + "\n"
    if repair is not None:
        text += REPAIR.format(problems=_bullets(repair.problems))
    return text


def read_output(directory: Path) -> tuple[str | None, str]:
    """`orders.json`'s text (None if it is missing or not UTF-8) and `notes.md`'s
    (empty if missing)."""
    return _read(directory / ORDERS), _read(directory / NOTES) or ""


def _write_files(directory: Path, files: Mapping[str, str], what: str) -> None:
    """Writes the files; names must be plain and distinct ignoring case, as some
    filesystems treat them."""
    directory.mkdir()
    folded = {name.casefold() for name in files}
    if len(folded) != len(files):
        raise ValueError(f"{what} file names clash ignoring case: {sorted(files)}")
    for name, text in sorted(files.items()):
        if Path(name).name != name or name.startswith("."):
            raise ValueError(f"not a {what} file name: {name!r}")
        _write(directory / name, text)


def _bullets(lines: Sequence[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _read(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
