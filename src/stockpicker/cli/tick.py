"""`sp tick show <run> <tick>`: every event recorded for one tick of a run.

Events are shown generically, whatever their kind: a header with the step and
kind, then the event's data as indented `key: value` lines, so a new kind needs
no change here.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.errors import reporting
from stockpicker.core.datadir import DataDir, resolve_data_dir
from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.events import Event, LedgerError
from stockpicker.ledger.store import Ledger

_INDENT = "  "


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="tick_action", metavar="<action>", required=True)
    show = actions.add_parser("show", help="show every event recorded for one tick of a run")
    show.add_argument("run", help="the run's ID")
    show.add_argument(
        "tick", type=_sequence, help="the tick's sequence number (0: the run's start)"
    )


def _sequence(text: str) -> int:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"not a tick sequence number: {text!r}")
    return int(text)


def _run(args: argparse.Namespace, out: TextIO) -> int:
    ledger = Ledger(DataDir(resolve_data_dir()))
    events = ledger.events(args.run, tick=args.tick)
    if not events:
        if not ledger.events(args.run, tick=0):
            raise LedgerError(f"no run {args.run!r} in the ledger")
        raise LedgerError(f"run {args.run} has no events at tick {args.tick}")
    out.write("\n".join(render_tick(events)) + "\n")
    return 0


def render_tick(events: Sequence[Event]) -> list[str]:
    """A tick's heading, then each event: `[step] kind` and its data."""
    first = events[0]
    count = f"{len(events)} event{'' if len(events) == 1 else 's'}"
    lines = [f"run {first.run}, tick {first.tick}, as of {format_instant(first.at)}: {count}"]
    for event in events:
        lines += ["", f"[{event.step}] {event.kind}"]
        lines += _value(event.data, 1) if event.data else [f"{_INDENT}(no data)"]
    return lines


def _value(value: Any, depth: int) -> list[str]:
    """The lines of a JSON object or array's members, `depth` indents in."""
    pad = _INDENT * depth
    items: list[tuple[str, Any]]
    if isinstance(value, Mapping):
        items = [(f"{key}:", value[key]) for key in sorted(value)]
    else:
        items = [("-", item) for item in value]
    lines: list[str] = []
    for label, item in items:
        if isinstance(item, Mapping | list) and item:
            lines += [f"{pad}{label}", *_value(item, depth + 1)]
        elif isinstance(item, str) and "\n" in item:
            lines += [f"{pad}{label} |", *(f"{pad}{_INDENT}{part}" for part in item.split("\n"))]
        else:
            lines.append(f"{pad}{label} {_scalar(item)}")
    return lines


def _scalar(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value)


TICK = Command("tick", "work with a run's ticks", _arguments, reporting("tick", _run))
