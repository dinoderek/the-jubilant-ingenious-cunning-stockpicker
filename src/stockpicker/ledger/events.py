"""Ledger events: what happened to a run, one JSON line each.

An event is keyed by its run, its tick sequence and a step name, never by a
calendar date. Tick 0 holds a run's own events, such as its start; ticks from 1
are the clock's ticks. `at` is the tick's as-of instant (the run's start for
tick 0), so every event of one tick shares it. The envelope carries no
wall-clock time; a time the harness records on purpose (a fetch, a creation, a
session's start and end) goes in `data`. A line is canonical JSON:

    {"at":"…Z","data":{…},"kind":"fill","run":"r1","schema":1,"step":"fill/AAPL","tick":3}

`schema` versions the envelope and the five fixed payloads below. A reader
refuses a version it does not know; changing a fixed payload's fields or their
meaning means a new version and a reader for both.

    kind        step          payload (schema 1)
    run         run           starting_cash (money), plus any details its writer adds
    tick        tick          next_due (instant), skipped (bool)
    snapshot    snapshot      as_of (instant), prices: symbol to price
    fill        fill/<SYM>    symbol, quantity (negative sells), price, cost (money): `Fill`
    valuation   valuation     cash, positions, total (money; positions and total null
                              while a holding is unpriced), unpriced (symbols)

Replay reads `starting_cash`, `prices` and the fill fields, and ignores any
others. The builders below write the first four; `valuation_event` in
`stockpicker.ledger.replay` writes `valuation`. Any other kind (`package`,
`briefing`, `orders`, `session`, `execution`, or a new one) carries the JSON object
its writer defines, and `sp tick show` shows every kind.

Numbers are decimal strings, and money is `{"amount": "…", "currency": "USD"}`,
so values survive the round trip exactly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from stockpicker.core.records import encode_json
from stockpicker.core.timeutil import format_instant, parse_instant, require_utc
from stockpicker.core.types import Money, PriceSnapshot, Symbol, Tick, parse_symbol

SCHEMA = 1
MAX_TICK = 2**63  # SQLite's integers are signed 64-bit

RUN = "run"
TICK = "tick"
SNAPSHOT = "snapshot"
ORDERS = "orders"
FILL = "fill"
VALUATION = "valuation"
SESSION = "session"
PACKAGE = "package"
LATE = "the decision window passed before the tick was decided"
"""The `error` of an `orders` event when the decision window had passed: a hold, not a
failure."""

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_STEP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_KIND = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_ENVELOPE = frozenset({"schema", "run", "tick", "step", "kind", "at", "data"})


class LedgerError(Exception):
    """An event, or the ledger, that breaks the ledger's rules."""


def parse_run_id(text: str) -> str:
    """A run ID: up to 64 letters, digits, `.`, `_` or `-`, starting with a letter or digit."""
    if not _RUN_ID.fullmatch(text):
        raise LedgerError(f"not a run ID: {text!r}")
    return text


@dataclass(frozen=True)
class Event:
    """One ledger event. `data` must be a JSON object; it is copied as JSON on creation."""

    run: str
    tick: int
    step: str
    kind: str
    at: datetime
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        parse_run_id(self.run)
        if (
            isinstance(self.tick, bool)
            or not isinstance(self.tick, int)
            or not 0 <= self.tick < MAX_TICK
        ):
            raise LedgerError(
                f"tick must be a whole number from 0 to {MAX_TICK - 1}, got {self.tick!r}"
            )
        if not _STEP.fullmatch(self.step):
            raise LedgerError(f"not a step name: {self.step!r}")
        if not _KIND.fullmatch(self.kind):
            raise LedgerError(f"not an event kind: {self.kind!r}")
        try:
            require_utc(self.at, "at")
        except ValueError as error:
            raise LedgerError(str(error)) from error
        if not isinstance(self.data, Mapping):
            raise LedgerError("event data must be a JSON object")
        try:
            text = encode_json(self.data)
        except (TypeError, ValueError) as error:
            raise LedgerError(f"event data is not JSON: {error}") from error
        # A deep copy in JSON's own shapes, so an event equals itself read back.
        object.__setattr__(self, "data", json.loads(text))

    @property
    def key(self) -> tuple[str, int, str]:
        """What makes the event unique in the ledger: run, tick and step."""
        return self.run, self.tick, self.step

    def to_record(self) -> dict[str, Any]:
        """The event as the JSON object a ledger line holds."""
        return {
            "schema": SCHEMA,
            "run": self.run,
            "tick": self.tick,
            "step": self.step,
            "kind": self.kind,
            "at": format_instant(self.at),
            "data": self.data,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Event:
        """Reads a ledger line's object; raises LedgerError for anything else."""
        if record.get("schema") != SCHEMA:
            raise LedgerError(f"unknown event schema {record.get('schema')!r}; expected {SCHEMA}")
        if set(record) != _ENVELOPE:
            raise LedgerError(f"event fields must be {sorted(_ENVELOPE)}, got {sorted(record)}")
        for name in ("run", "step", "kind", "at"):
            if not isinstance(record[name], str):
                raise LedgerError(f"event {name} must be a string, got {record[name]!r}")
        try:
            at = parse_instant(record["at"])
        except ValueError as error:
            raise LedgerError(str(error)) from error
        return cls(
            record["run"], record["tick"], record["step"], record["kind"], at, record["data"]
        )


def money_data(money: Money) -> dict[str, str]:
    """Money as event data."""
    return {"amount": str(money.amount), "currency": money.currency}


def read_money(data: Mapping[str, Any], name: str) -> Money:
    """The money held in `data[name]`."""
    value = data.get(name)
    if not isinstance(value, Mapping) or set(value) != {"amount", "currency"}:
        raise LedgerError(f"{name} must be money: {{amount, currency}}, got {value!r}")
    try:
        return Money(read_decimal(value, "amount"), str(value["currency"]))
    except ValueError as error:
        raise LedgerError(f"{name}: {error}") from error


def read_decimal(data: Mapping[str, Any], name: str) -> Decimal:
    """The finite decimal held as a string in `data[name]`."""
    value = data.get(name)
    if not isinstance(value, str):
        raise LedgerError(f"{name} must be a decimal string, got {value!r}")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise LedgerError(f"{name} is not a decimal: {value!r}") from error
    if not number.is_finite():
        raise LedgerError(f"{name} must be finite, got {value!r}")
    return number


def read_symbol(data: Mapping[str, Any], name: str) -> Symbol:
    """The ticker symbol held in `data[name]`."""
    value = data.get(name)
    try:
        return parse_symbol(value if isinstance(value, str) else "")
    except ValueError as error:
        raise LedgerError(f"{name} must be a ticker symbol, got {value!r}") from error


def run_event(run: str, start: datetime, starting_cash: Money, **extra: Any) -> Event:
    """A run's start, at tick 0: the cash replay begins from, plus any other details."""
    return Event(run, 0, RUN, RUN, start, {**extra, "starting_cash": money_data(starting_cash)})


def tick_event(run: str, tick: Tick, skipped: bool) -> Event:
    """That the clock reached a tick, and whether its decision window had passed."""
    data = {"next_due": format_instant(tick.next_due), "skipped": skipped}
    return Event(run, tick.sequence, TICK, TICK, tick.as_of, data)


def snapshot_event(run: str, tick: Tick, snapshot: PriceSnapshot) -> Event:
    """The tick's price snapshot: the prices the run is marked at."""
    prices = {symbol: str(price) for symbol, price in sorted(snapshot.prices.items())}
    data = {"as_of": format_instant(snapshot.as_of), "prices": prices}
    return Event(run, tick.sequence, SNAPSHOT, SNAPSHOT, tick.as_of, data)


@dataclass(frozen=True)
class Fill:
    """A filled order: `quantity` shares (negative to sell) at `price`, paying `cost`."""

    symbol: Symbol
    quantity: Decimal
    price: Decimal
    cost: Money

    def __post_init__(self) -> None:
        if not self.quantity.is_finite():
            raise LedgerError(f"fill quantity must be finite, got {self.quantity}")
        if not self.price.is_finite() or self.price <= 0:
            raise LedgerError(f"fill price must be positive, got {self.price}")

    def to_data(self) -> dict[str, Any]:
        """The fill as event data."""
        return {
            "symbol": self.symbol,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "cost": money_data(self.cost),
        }

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> Fill:
        """Reads a fill event's data; raises LedgerError if it is not a fill."""
        return cls(
            read_symbol(data, "symbol"),
            read_decimal(data, "quantity"),
            read_decimal(data, "price"),
            read_money(data, "cost"),
        )


def fill_event(run: str, tick: Tick, fill: Fill) -> Event:
    """A filled order, under the step `fill/<symbol>`: one fill per symbol per tick."""
    return Event(run, tick.sequence, f"{FILL}/{fill.symbol}", FILL, tick.as_of, fill.to_data())


def read_prices(data: Mapping[str, Any]) -> dict[Symbol, Decimal]:
    """A snapshot event's prices: ticker symbols to positive decimals."""
    prices = data.get("prices")
    if not isinstance(prices, Mapping):
        raise LedgerError("snapshot prices must be an object")
    read: dict[Symbol, Decimal] = {}
    for name in prices:
        price = read_decimal(prices, name)
        if price <= 0:
            raise LedgerError(f"snapshot price of {name} must be positive, got {price}")
        read[read_symbol({"symbol": name}, "symbol")] = price
    return read


def check_payload(event: Event, currency: str | None) -> None:
    """Refuses a run, snapshot or fill event that replay could not add up.

    `currency` is the run's, from its run event; it is unused for the run event itself.
    A snapshot must use the step `snapshot` (one per tick), and a fill `fill/<symbol>`
    (one per symbol per tick), paying its cost in the run's currency.
    """
    if event.kind == RUN:
        read_money(event.data, "starting_cash")
    elif event.kind == SNAPSHOT:
        if event.step != SNAPSHOT:
            raise LedgerError(f"a snapshot's step must be {SNAPSHOT}, got {event.step}")
        read_prices(event.data)
    elif event.kind == FILL:
        fill = Fill.from_data(event.data)
        if event.step != f"{FILL}/{fill.symbol}":
            raise LedgerError(f"a fill of {fill.symbol} must use the step {FILL}/{fill.symbol}")
        if fill.cost.currency != currency:
            raise LedgerError(f"fill cost is in {fill.cost.currency}, the run in {currency}")
