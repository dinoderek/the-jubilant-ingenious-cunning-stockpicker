"""The briefing a run's events add up to."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from stockpicker.collector.inputs import load_inputs
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Money, PriceSnapshot, Symbol, Tick
from stockpicker.ledger.events import (
    Event,
    Fill,
    fill_event,
    run_event,
    snapshot_event,
    tick_event,
)
from stockpicker.ledger.replay import replay, valuation_event
from stockpicker.pickers.briefing import LastFills, PastFill, Performance, Position
from stockpicker.runner.briefing import package_briefing, run_situation
from tests.stockpicker.collector.test_inputs import PORTFOLIO, made, run
from tests.stockpicker.research.test_researchset import CUTOFF, DAY
from tests.stockpicker.runner.simulated import AAPL, KO

START = datetime(2026, 11, 30, 20, tzinfo=UTC)
IBM = "IBM"


def tick(sequence: int) -> Tick:
    at = START + timedelta(days=sequence)
    return Tick(sequence, at, at + timedelta(days=1))


def usd(amount: str) -> Money:
    return Money(Decimal(amount))


def priced(sequence: int, events: list[Event], **prices: str) -> list[Event]:
    """Records the tick, its snapshot and its valuation onto the events."""
    snapshot = PriceSnapshot(
        tick(sequence).as_of, {Symbol(s): Decimal(p) for s, p in prices.items()}
    )
    events += [
        tick_event("r", tick(sequence), False),
        snapshot_event("r", tick(sequence), snapshot),
    ]
    events.append(valuation_event(replay(events), tick(sequence)))
    return events


def test_a_run_situation_is_the_run_before_this_tick_s_fills() -> None:
    events = priced(1, [run_event("r", START, usd("1000"))], AAPL="10", KO="20")
    events += [
        fill_event("r", tick(1), Fill(AAPL, Decimal(50), Decimal(10), usd("0.5"))),
        fill_event("r", tick(1), Fill(KO, Decimal(20), Decimal(20), usd("0.2"))),
    ]
    events = priced(2, events, AAPL="12", KO="18")
    situation = run_situation(events, tick(2))
    assert (situation.run, situation.tick, situation.next_tick) == ("r", 2, tick(2).next_due)
    assert situation.portfolio.cash == usd("99.3")
    assert situation.portfolio.positions == {AAPL: Decimal(50), KO: Decimal(20)}
    assert situation.starting_value == Decimal(1000)
    assert situation.earlier_values == (Decimal(1000),)
    assert situation.last_fills == LastFills(
        1,
        (
            PastFill(AAPL, Decimal(50), Decimal(10), Decimal("0.5")),
            PastFill(KO, Decimal(20), Decimal(20), Decimal("0.2")),
        ),
    )


def test_a_run_situation_has_the_latest_fills_and_every_known_earlier_value() -> None:
    events = priced(1, [run_event("r", START, usd("1000"))], AAPL="10")
    events.append(fill_event("r", tick(1), Fill(AAPL, Decimal(100), Decimal(10), usd("0"))))
    events.append(fill_event("r", tick(1), Fill(KO, Decimal(1), Decimal(20), usd("0"))))
    events = priced(2, events, AAPL="12")  # KO has no price: an unknown value
    events.append(fill_event("r", tick(2), Fill(AAPL, Decimal(-10), Decimal(12), usd("0"))))
    events = priced(3, events, AAPL="9", KO="20")
    situation = run_situation(events, tick(3))
    assert situation.last_fills == LastFills(
        2, (PastFill(AAPL, Decimal(-10), Decimal(12), Decimal(0)),)
    )
    assert situation.earlier_values == (Decimal(1000),)
    assert situation.portfolio.positions == {AAPL: Decimal(90), KO: Decimal(1)}


def test_the_first_tick_s_situation_has_no_earlier_valuation_or_fills() -> None:
    situation = run_situation(priced(1, [run_event("r", START, usd("1000"))]), tick(1))
    assert situation.portfolio.positions == {}
    assert (situation.earlier_values, situation.last_fills) == ((), None)


def test_a_package_briefing_values_the_run_at_the_last_closes(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    inputs = load_inputs(data, made(data))
    fills = LastFills(2, (PastFill(Symbol("AAPL"), Decimal(10), Decimal("99"), Decimal("0.5")),))
    situation = replace(run("r", AAPL="10", GS="2"), last_fills=fills)
    briefing = package_briefing(inputs, situation, PORTFOLIO)
    assert (briefing.run, briefing.tick) == ("r", 3)
    assert briefing.now == briefing.prices_as_of == CUTOFF
    assert briefing.next_tick == CUTOFF + DAY
    assert briefing.last_fills == fills
    # Cash 50,000 + 10 AAPL at 104.25 + 2 GS at 304.25 = 51,651.
    assert briefing.positions == (
        Position(
            Symbol("AAPL"), Decimal(10), Decimal("104.25"), Decimal("1042.5"), Decimal("0.020184")
        ),
        Position(
            Symbol("GS"), Decimal(2), Decimal("304.25"), Decimal("608.5"), Decimal("0.011781")
        ),
    )
    assert briefing.performance == Performance(
        starting_value=Decimal(100000),
        value=Decimal("51651.0"),
        return_since_start=Decimal("-0.48349"),
        return_since_last_tick=Decimal("-0.488604"),
        peak_value=Decimal(101000),
        drawdown=Decimal("-0.488604"),
    )
    # The universe: the served members, and what the run holds that the package still prices.
    assert briefing.constraints.universe == (Symbol("AAPL"), Symbol("GS"), Symbol("MSFT"))
    assert (briefing.constraints.max_position_weight, briefing.constraints.trade_cost_bps) == (
        PORTFOLIO.max_position_weight,
        PORTFOLIO.trade_cost_bps,
    )


def test_a_package_briefing_without_holdings_has_the_members_only(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    inputs = load_inputs(data, made(data))
    briefing = package_briefing(inputs, run("r"), PORTFOLIO)
    assert briefing.positions == ()
    assert briefing.constraints.universe == (Symbol("AAPL"), Symbol("MSFT"))
    assert briefing.performance.value == Decimal(50000)


def test_a_package_briefing_leaves_values_unknown_for_a_holding_the_package_does_not_price(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    inputs = load_inputs(data, made(data))
    briefing = package_briefing(inputs, run("r", **{IBM: "3"}), PORTFOLIO)
    (position,) = briefing.positions
    assert (position.price, position.value, position.weight) == (None, None, None)
    assert briefing.performance.value is None
    assert briefing.performance.return_since_start is None
    assert "IBM" not in briefing.constraints.universe
