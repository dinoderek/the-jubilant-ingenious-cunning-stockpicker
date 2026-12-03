from datetime import timedelta
from decimal import Context, Decimal, Inexact, localcontext
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Money
from stockpicker.ledger.events import (
    Event,
    Fill,
    LedgerError,
    fill_event,
    run_event,
    snapshot_event,
)
from stockpicker.ledger.replay import RunState, replay, state_at, valuation_event
from stockpicker.ledger.store import Ledger
from tests.stockpicker.ledger.scripted import (
    AAPL,
    AT,
    MSFT,
    START,
    record_script,
    script,
    snapshot,
    tick,
    usd,
)


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    return record_script(Ledger(DataDir(tmp_path)))


def summary(state: RunState) -> tuple[object, ...]:
    return (
        state.tick,
        state.portfolio.cash,
        dict(state.portfolio.positions),
        dict(state.marks),
        state.value,
    )


AFTER = {
    0: (0, usd("100000"), {}, {}, usd("100000")),
    1: (
        1,
        usd("79990"),
        {AAPL: Decimal(100), MSFT: Decimal(50)},
        {AAPL: Decimal(100), MSFT: Decimal(200)},
        usd("99990"),
    ),
    2: (
        2,
        usd("84387.8"),
        {AAPL: Decimal(60), MSFT: Decimal(50)},
        {AAPL: Decimal(110), MSFT: Decimal(190)},
        usd("100487.8"),
    ),
    4: (
        4,
        usd("94132.925"),
        {AAPL: Decimal(60)},  # MSFT sold out, so no longer held
        {AAPL: Decimal(110), MSFT: Decimal(195)},  # AAPL's mark carried from tick 2
        usd("100732.925"),
    ),
    5: (
        5,
        usd("94132.925"),
        {AAPL: Decimal(60)},
        {AAPL: Decimal(120), MSFT: Decimal(210)},
        usd("101332.925"),
    ),
}
AFTER[3] = (3, *AFTER[2][1:])  # a skipped tick changes nothing


@pytest.mark.parametrize("sequence", [1, 2, 3, 4, 5])
def test_state_at_each_tick(ledger: Ledger, sequence: int) -> None:
    state = state_at(ledger, "r1", AT[sequence])
    assert summary(state) == AFTER[sequence]
    assert state.tick_at == AT[sequence]


@pytest.mark.parametrize("sequence", [1, 2, 3, 4, 5])
def test_state_between_ticks_is_the_state_after_the_last_one(ledger: Ledger, sequence: int) -> None:
    following = AT.get(sequence + 1, AT[sequence] + timedelta(days=30))
    for at in (AT[sequence] + timedelta(microseconds=1), following - timedelta(microseconds=1)):
        assert summary(state_at(ledger, "r1", at)) == AFTER[sequence]


def test_state_from_the_start_until_the_first_tick(ledger: Ledger) -> None:
    for at in (START, AT[1] - timedelta(seconds=1)):
        state = state_at(ledger, "r1", at)
        assert summary(state) == AFTER[0]
        assert state.tick_at == START


def test_state_with_no_instant_is_after_the_last_event(ledger: Ledger) -> None:
    assert summary(state_at(ledger, "r1")) == AFTER[5]
    assert summary(state_at(ledger, "r2")) == (1, usd("50000"), {}, {}, usd("50000"))


def test_runs_are_replayed_apart(ledger: Ledger) -> None:
    assert state_at(ledger, "r2", AT[2]).portfolio.positions == {}


def test_state_before_the_start_or_of_no_run_is_an_error(ledger: Ledger) -> None:
    with pytest.raises(LedgerError, match="had not started"):
        state_at(ledger, "r1", START - timedelta(microseconds=1))
    with pytest.raises(LedgerError, match="no run 'nobody'"):
        state_at(ledger, "nobody", AT[1])


def test_replaying_the_whole_script_matches_the_ledger() -> None:
    events = [e for e in script() if e.run == "r1"]
    assert summary(replay(events)) == AFTER[5]


def test_a_held_symbol_with_no_price_has_no_value() -> None:
    events = [
        run_event("r1", START, usd("100")),
        fill_event("r1", tick(1), Fill(AAPL, Decimal(1), Decimal(10), usd("0"))),
    ]
    state = replay(events)
    assert state.unpriced == (AAPL,)
    assert state.value is None
    assert replay([*events, snapshot_event("r1", tick(1), snapshot(1, AAPL="11"))]).value == usd(
        "101"
    )


START_EVENT = run_event("r1", START, usd("100"))
ONE_AAPL = Fill(AAPL, Decimal(1), Decimal(1), usd("0"))


@pytest.mark.parametrize(
    ("events", "message"),
    [
        ([], "must begin with its run event"),
        ([Event("r1", 1, "tick", "tick", AT[1])], "must begin with its run event"),
        ([START_EVENT, run_event("r2", START, usd("1"))], "cannot replay run r2"),
        ([START_EVENT, Event("r1", 1, "x", "run", AT[1])], "second run event"),
        (
            [
                START_EVENT,
                fill_event(
                    "r1", tick(1), Fill(AAPL, Decimal(1), Decimal(1), Money(Decimal(1), "EUR"))
                ),
            ],
            "tick 1 fill: cannot mix USD and EUR",
        ),
        (
            [
                START_EVENT,
                Event("r1", 1, "fill/AAPL", "fill", AT[1], {**ONE_AAPL.to_data(), "price": "0"}),
            ],
            "tick 1 fill: fill price must be positive",
        ),
        (
            [START_EVENT, Event("r1", 1, "snapshot", "snapshot", AT[1], {"prices": [1]})],
            "prices must be an object",
        ),
        (
            [
                START_EVENT,
                Event("r1", 1, "snapshot", "snapshot", AT[1], {"prices": {"AAPL": "-1"}}),
            ],
            "price of AAPL must be positive",
        ),
        (
            [START_EVENT, Event("r1", 1, "snapshot", "snapshot", AT[1], {"prices": {"x": "1"}})],
            "ticker symbol",
        ),
        ([Event("r1", 0, "run", "run", START, {})], "starting_cash must be money"),
    ],
)
def test_replay_refuses_events_it_cannot_add_up(events: list[Event], message: str) -> None:
    with pytest.raises(LedgerError, match=message):
        replay(events)


def test_valuations_use_the_marks_replay_holds() -> None:
    valuations = {e.tick: e.data for e in script() if e.kind == "valuation"}
    assert valuations[1] == {
        "cash": {"amount": "79990", "currency": "USD"},
        "positions": {"amount": "20000", "currency": "USD"},
        "total": {"amount": "99990", "currency": "USD"},
        "unpriced": [],
    }
    # Tick 4's snapshot lacks AAPL: it is valued at its tick-2 price, as `sp state` does.
    assert valuations[4]["total"] == {"amount": "100732.925", "currency": "USD"}


def test_a_valuation_with_an_unpriced_holding_has_no_total() -> None:
    events = [
        run_event("r1", START, usd("100")),
        fill_event("r1", tick(1), Fill(AAPL, Decimal(1), Decimal(10), usd("0"))),
    ]
    event = valuation_event(replay(events), tick(1))
    assert (event.run, event.tick, event.step, event.kind, event.at) == (
        "r1",
        1,
        "valuation",
        "valuation",
        AT[1],
    )
    assert event.data == {
        "cash": {"amount": "90", "currency": "USD"},
        "positions": None,
        "total": None,
        "unpriced": ["AAPL"],
    }


def test_a_valuation_needs_the_state_at_its_tick() -> None:
    state = replay([run_event("r1", START, usd("100"))])
    with pytest.raises(LedgerError, match="state is at tick 0, not 1"):
        valuation_event(state, tick(1))


def test_replay_adds_up_long_fills_exactly() -> None:
    quantity, price = Decimal("40500.00001234567890123"), Decimal("123.45678912")
    cost = Decimal("1.66666123456789")
    events = [
        run_event("r1", START, usd("10000000")),
        fill_event("r1", tick(1), Fill(AAPL, quantity, price, usd(str(cost)))),
        snapshot_event("r1", tick(1), snapshot(1, AAPL="130.00000001")),
    ]
    state = replay(events)
    with localcontext(Context(prec=60, traps=[Inexact])):
        cash = Decimal(10000000) - quantity * price - cost
        expected = cash + quantity * Decimal("130.00000001")
    assert len(cash.as_tuple().digits) > 28  # beyond Python's default precision
    assert state.portfolio.cash.amount == cash
    assert state.value == usd(str(expected))
    assert valuation_event(state, tick(1)).data["total"]["amount"] == str(expected)


def test_replay_refuses_sums_it_cannot_make_exact() -> None:
    long = Decimal("1." + "1" * 40)
    events = [
        run_event("r1", START, usd("1")),
        fill_event("r1", tick(1), Fill(AAPL, long, long, usd("0"))),
    ]
    with pytest.raises(LedgerError, match="more than 60 digits"):
        replay(events)
