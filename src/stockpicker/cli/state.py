"""`sp state <run> [--at T]`: a run's positions, cash and value at an instant."""

from __future__ import annotations

import argparse
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.errors import instant, reporting
from stockpicker.core.datadir import DataDir, resolve_data_dir
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Money
from stockpicker.ledger.replay import RunState, state_at
from stockpicker.ledger.store import Ledger

_CENT = Decimal("0.01")


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("run", help="the run's ID")
    parser.add_argument(
        "--at",
        type=instant,
        metavar="INSTANT",
        help="UTC instant such as 2026-12-03T21:15:00Z (default: after the last recorded tick)",
    )


def _run(args: argparse.Namespace, out: TextIO) -> int:
    ledger = Ledger(DataDir(resolve_data_dir()))
    state = state_at(ledger, args.run, args.at)
    asked = f" at {format_instant(args.at)}" if args.at else ""
    out.write(
        f"run {state.run}{asked}: after tick {state.tick} (as of {format_instant(state.tick_at)})\n"
    )
    out.write("".join(f"{line}\n" for line in render_state(state)))
    return 0


def render_state(state: RunState) -> list[str]:
    """The cash, position and value lines of `sp state`."""
    lines = [f"cash: {money(state.portfolio.cash)}"]
    positions = sorted(state.portfolio.positions.items())
    lines.append("positions:" if positions else "positions: none")
    currency = state.portfolio.cash.currency
    for symbol, quantity in positions:
        mark = state.marks.get(symbol)
        if mark is None:
            lines.append(f"  {symbol} {quantity:f}, no price yet")
        else:
            worth = money(Money(quantity * mark, currency))
            lines.append(f"  {symbol} {quantity:f} at {mark:f}: {worth}")
    value = state.value
    if value is None:
        lines.append(f"value: unknown, no price for {', '.join(state.unpriced)}")
    else:
        lines.append(f"value: {money(value)}")
    return lines


def money(amount: Money) -> str:
    """Money rounded to the cent, with its currency."""
    return f"{amount.amount.quantize(_CENT, rounding=ROUND_HALF_EVEN):f} {amount.currency}"


STATE = Command(
    "state",
    "show a run's positions, cash and value at an instant",
    _arguments,
    reporting("state", _run),
)
