"""`sp tick`: run every due tick; `sp tick show <run> <tick>`: one tick's events.

`sp tick` runs every tick that is due for every active run of the experiments
(`stockpicker.runner.tick`); a repeat runs only what has since come due. It
prints one line per tick it ran or skipped, then each run it could not tick,
and then exits 1.

`sp tick show` shows events generically, whatever their kind: a header with the
step and kind, then the event's data as indented `key: value` lines, so a new
kind needs no change here.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, experiments, reporting
from stockpicker.core.clock import ClockError
from stockpicker.core.timeutil import format_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.data.capture import Pacing, SourceFactory
from stockpicker.data.yahoo import YahooSource
from stockpicker.ledger.events import MAX_TICK, Event, LedgerError
from stockpicker.ledger.store import Ledger
from stockpicker.runner.tick import Inputs, Report, RunnerError, run_due

_INDENT = "  "


def tick_command(source: SourceFactory = YahooSource, pacing: Pacing | None = None) -> Command:
    """The command, capturing from `source` (Yahoo by default) on `pacing`'s clock."""
    paced = pacing or Pacing()

    def run(args: argparse.Namespace, out: TextIO) -> int:
        if args.tick_action == "show":
            return _show(args, out)
        try:
            inputs = Inputs(data_dir(), experiments(args.experiments), source, paced)
            report = run_due(inputs)
        except (ConfigError, ClockError, RunnerError) as error:
            raise CommandError(str(error)) from error
        out.write("".join(f"{line}\n" for line in render_results(report)))
        return 1 if report.failures else 0

    return Command("tick", "run every due tick, or show one", _arguments, reporting("tick", run))


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--experiments",
        type=Path,
        default=Path("experiments"),
        help="the experiments directory (default: experiments)",
    )
    actions = parser.add_subparsers(dest="tick_action", metavar="<action>")
    show = actions.add_parser("show", help="show every event recorded for one tick of a run")
    show.add_argument("run", help="the run's ID")
    show.add_argument(
        "tick", type=_sequence, help="the tick's sequence number (0: the run's start)"
    )


def _sequence(text: str) -> int:
    if not text.isdecimal() or int(text) >= MAX_TICK:
        raise argparse.ArgumentTypeError(f"not a tick sequence number: {text!r}")
    return int(text)


def render_results(report: Report) -> list[str]:
    """One line per tick run or skipped, with any symbols its capture lacked, then one
    per run that could not tick."""
    failed = [f"{f.run}: not ticked: {f.error}" for f in report.failures]
    if not report.ticks:
        return failed or ["no tick is due"]
    lines: list[str] = []
    for result in report.ticks:
        head = f"{result.run} tick {result.tick.sequence} at {format_instant(result.tick.as_of)}"
        if result.skipped:
            lines.append(f"{head}: skipped, its decision window had passed")
            continue
        fills = f"{result.fills} fill{'' if result.fills == 1 else 's'}"
        lines.append(f"{head}: {fills}, {result.rejections} rejected")
        if result.error is not None:
            lines.append(f"  held: {result.error}")
        if result.missing:
            lines.append(f"  missing from the capture: {', '.join(result.missing)}")
    return lines + failed


def _show(args: argparse.Namespace, out: TextIO) -> int:
    ledger = Ledger(data_dir(existing=True))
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
