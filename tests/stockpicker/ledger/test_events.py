from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from stockpicker.core.types import Money, PortfolioState, PriceSnapshot, Symbol, Tick
from stockpicker.ledger.events import (
    SCHEMA,
    Event,
    Fill,
    LedgerError,
    fill_event,
    money_data,
    parse_run_id,
    read_decimal,
    read_money,
    read_symbol,
    run_event,
    snapshot_event,
    tick_event,
    valuation_event,
)

AT = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
TICK = Tick(4, AT, AT + timedelta(days=1))
AAPL = Symbol("AAPL")


@pytest.mark.parametrize("run", ["r1", "mvp-2026.a_b", "A" * 64])
def test_run_ids(run: str) -> None:
    assert parse_run_id(run) == run


@pytest.mark.parametrize("run", ["", "-r", "r 1", "r/1", "A" * 65])
def test_bad_run_ids_are_refused(run: str) -> None:
    with pytest.raises(LedgerError, match="not a run ID"):
        parse_run_id(run)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"run": "a b"}, "not a run ID"),
        ({"tick": -1}, "tick must be"),
        ({"tick": True}, "tick must be"),
        ({"tick": 1.0}, "tick must be"),
        ({"step": ""}, "not a step name"),
        ({"step": "a b"}, "not a step name"),
        ({"kind": "Fill"}, "not an event kind"),
        ({"at": datetime(2026, 12, 3, 21, 15)}, "UTC"),
        ({"at": datetime(2026, 12, 3, tzinfo=timezone(timedelta(hours=1)))}, "UTC"),
        ({"data": ["not", "an", "object"]}, "JSON object"),
        ({"data": {"x": Decimal(1)}}, "not JSON"),
        ({"data": {"x": float("nan")}}, "not JSON"),
    ],
)
def test_bad_events_are_refused(changes: dict[str, Any], message: str) -> None:
    fields: dict[str, Any] = {
        "run": "r1",
        "tick": 1,
        "step": "s",
        "kind": "k",
        "at": AT,
        "data": {},
    }
    with pytest.raises(LedgerError, match=message):
        Event(**{**fields, **changes})


def test_an_event_round_trips_through_its_record() -> None:
    event = Event("r1", 3, "fill/BRK.B", "fill", AT, {"n": [1, {"a": None}], "ok": True})
    record = event.to_record()
    assert record == {
        "schema": SCHEMA,
        "run": "r1",
        "tick": 3,
        "step": "fill/BRK.B",
        "kind": "fill",
        "at": "2026-12-03T21:15:00Z",
        "data": {"n": [1, {"a": None}], "ok": True},
    }
    assert Event.from_record(record) == event
    assert event.key == ("r1", 3, "fill/BRK.B")


def test_event_data_is_a_json_copy() -> None:
    nested = {"items": [1, 2]}
    data: dict[str, Any] = {"nested": nested, "pair": (1, 2)}
    event = Event("r1", 1, "s", "k", AT, data)
    nested["items"].append(3)
    data["extra"] = 1
    assert event.data == {"nested": {"items": [1, 2]}, "pair": [1, 2]}
    assert Event.from_record(event.to_record()) == event


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema": 2}, "unknown event schema 2"),
        ({"schema": None}, "unknown event schema None"),
        ({"extra": 1}, "event fields must be"),
        ({"run": 7}, "event run must be a string"),
        ({"at": "2026-12-03T21:15:00+00:00"}, "must end in Z"),
        ({"tick": "1"}, "tick must be"),
    ],
)
def test_bad_records_are_refused(changes: dict[str, Any], message: str) -> None:
    record = {**Event("r1", 1, "s", "k", AT).to_record(), **changes}
    with pytest.raises(LedgerError, match=message):
        Event.from_record(record)


def test_a_record_missing_a_field_is_refused() -> None:
    record = Event("r1", 1, "s", "k", AT).to_record()
    del record["data"]
    with pytest.raises(LedgerError, match="event fields must be"):
        Event.from_record(record)


def test_run_event() -> None:
    event = run_event("r1", AT, Money(Decimal("100000.00")), experiment="mvp")
    assert (event.tick, event.step, event.kind, event.at) == (0, "run", "run", AT)
    assert event.data == {
        "experiment": "mvp",
        "starting_cash": {"amount": "100000.00", "currency": "USD"},
    }


def test_tick_event() -> None:
    event = tick_event("r1", TICK, skipped=True)
    assert (event.tick, event.step, event.kind, event.at) == (4, "tick", "tick", AT)
    assert event.data == {"next_due": "2026-12-04T21:15:00Z", "skipped": True}


def test_snapshot_event_sorts_its_prices() -> None:
    snapshot = PriceSnapshot(AT, {Symbol("MSFT"): Decimal("410.5"), AAPL: Decimal("190")})
    event = snapshot_event("r1", TICK, snapshot)
    assert (event.tick, event.step, event.kind) == (4, "snapshot", "snapshot")
    assert list(event.data["prices"].items()) == [("AAPL", "190"), ("MSFT", "410.5")]
    assert event.data["as_of"] == "2026-12-03T21:15:00Z"


def test_fill_event() -> None:
    fill = Fill(AAPL, Decimal("-2.5"), Decimal("190.10"), Money(Decimal("0.24")))
    event = fill_event("r1", TICK, fill)
    assert (event.tick, event.step, event.kind) == (4, "fill/AAPL", "fill")
    assert event.data == {
        "symbol": "AAPL",
        "quantity": "-2.5",
        "price": "190.10",
        "cost": {"amount": "0.24", "currency": "USD"},
    }
    assert Fill.from_data(event.data) == fill


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"price": "0"}, "fill price must be positive"),
        ({"symbol": None}, "ticker symbol"),
        ({"quantity": 1}, "decimal string"),
        ({"cost": "1"}, "must be money"),
    ],
)
def test_bad_fills_are_refused(changes: dict[str, Any], message: str) -> None:
    data = {**Fill(AAPL, Decimal(1), Decimal(1), Money(Decimal(0))).to_data(), **changes}
    with pytest.raises(LedgerError, match=message):
        Fill.from_data(data)


def test_valuation_event() -> None:
    portfolio = PortfolioState(Money(Decimal("100")), {AAPL: Decimal("2")})
    event = valuation_event("r1", TICK, portfolio, PriceSnapshot(AT, {AAPL: Decimal("10.5")}))
    assert (event.tick, event.step, event.kind) == (4, "valuation", "valuation")
    assert event.data == {
        "cash": money_data(Money(Decimal("100"))),
        "positions": money_data(Money(Decimal("21.0"))),
        "total": money_data(Money(Decimal("121.0"))),
    }


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (None, "must be money"),
        ({"amount": "1"}, "must be money"),
        ({"amount": 1, "currency": "USD"}, "must be a decimal string"),
        ({"amount": "1", "currency": "usd"}, "three-letter"),
    ],
)
def test_bad_money_is_refused(value: object, message: str) -> None:
    with pytest.raises(LedgerError, match=message):
        read_money({"m": value}, "m")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (None, "decimal string"),
        ("1.2.3", "not a decimal"),
        ("NaN", "finite"),
        ("Infinity", "finite"),
    ],
)
def test_bad_decimals_are_refused(value: object, message: str) -> None:
    with pytest.raises(LedgerError, match=message):
        read_decimal({"d": value}, "d")


@pytest.mark.parametrize("value", [None, 7, "aapl", ""])
def test_bad_symbols_are_refused(value: object) -> None:
    with pytest.raises(LedgerError, match="ticker symbol"):
        read_symbol({"s": value}, "s")
    assert read_symbol({"s": "BRK.B"}, "s") == Symbol("BRK.B")
