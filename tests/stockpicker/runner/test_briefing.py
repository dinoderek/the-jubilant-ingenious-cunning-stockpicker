"""The briefing a run's events add up to."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.config import ExperimentConfig, load_experiment
from stockpicker.core.types import Money, PriceSnapshot, Symbol, Tick
from stockpicker.ledger.events import (
    Event,
    Fill,
    LedgerError,
    fill_event,
    run_event,
    snapshot_event,
    tick_event,
)
from stockpicker.ledger.replay import replay, valuation_event
from stockpicker.pickers.briefing import LastFills, PastFill, Performance, Position
from stockpicker.runner.briefing import build_briefing
from tests.stockpicker.runner.simulated import AAPL, KO, MSFT, write_experiment

START = datetime(2026, 11, 30, 20, tzinfo=UTC)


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


@pytest.fixture(scope="module")
def config(tmp_path_factory: pytest.TempPathFactory) -> ExperimentConfig:
    return load_experiment(write_experiment(Path(tmp_path_factory.mktemp("exp"))))


def test_the_briefing_holds_the_run_before_it_trades(config: ExperimentConfig) -> None:
    events = priced(1, [run_event("r", START, usd("1000"))], AAPL="10", KO="20")
    events += [
        fill_event("r", tick(1), Fill(AAPL, Decimal(50), Decimal(10), usd("0.5"))),
        fill_event("r", tick(1), Fill(KO, Decimal(20), Decimal(20), usd("0.2"))),
    ]
    events = priced(2, events, AAPL="12", KO="18")
    briefing = build_briefing(events, tick(2), config)
    assert (briefing.run, briefing.tick, briefing.now, briefing.next_tick) == (
        "r",
        2,
        tick(2).as_of,
        tick(2).next_due,
    )
    assert briefing.prices_as_of == tick(2).as_of
    assert (briefing.currency, briefing.cash) == ("USD", Decimal("99.3"))
    assert briefing.positions == (
        Position(AAPL, Decimal(50), Decimal(12), Decimal(600), Decimal("0.566412")),
        Position(KO, Decimal(20), Decimal(18), Decimal(360), Decimal("0.339847")),
    )
    assert briefing.last_fills == LastFills(
        1,
        (
            PastFill(AAPL, Decimal(50), Decimal(10), Decimal("0.5")),
            PastFill(KO, Decimal(20), Decimal(20), Decimal("0.2")),
        ),
    )
    assert briefing.performance == Performance(
        starting_value=Decimal(1000),
        value=Decimal("1059.3"),
        return_since_start=Decimal("0.0593"),
        return_since_last_tick=Decimal("0.0593"),
        peak_value=Decimal("1059.3"),
        drawdown=Decimal(0),
    )
    assert briefing.constraints.universe == (AAPL, MSFT, KO)
    assert briefing.constraints.max_position_weight == Decimal("0.5")
    assert briefing.constraints.trade_cost_bps == Decimal(5)
    assert briefing.constraints.long_only
    assert briefing.constraints.fractional_shares


def test_a_fall_from_the_peak_and_the_latest_fills(config: ExperimentConfig) -> None:
    events = priced(1, [run_event("r", START, usd("1000"))], AAPL="10")
    events.append(fill_event("r", tick(1), Fill(AAPL, Decimal(100), Decimal(10), usd("0"))))
    events = priced(2, events, AAPL="12")
    events.append(fill_event("r", tick(2), Fill(AAPL, Decimal(-10), Decimal(12), usd("0"))))
    events = priced(3, events, AAPL="9")
    briefing = build_briefing(events, tick(3), config)
    assert briefing.last_fills == LastFills(
        2, (PastFill(AAPL, Decimal(-10), Decimal(12), Decimal(0)),)
    )
    # 120 cash and 90 shares at 9: 930, after a peak of 1200 at tick 2.
    assert briefing.performance == Performance(
        Decimal(1000),
        Decimal(930),
        Decimal("-0.07"),
        Decimal("-0.225"),
        Decimal(1200),
        Decimal("-0.225"),
    )


def test_an_unpriced_holding_leaves_values_unknown(config: ExperimentConfig) -> None:
    events = priced(1, [run_event("r", START, usd("1000"))], AAPL="10")
    events.append(fill_event("r", tick(1), Fill(KO, Decimal(1), Decimal(20), usd("0"))))
    events = priced(2, events, AAPL="11")
    briefing = build_briefing(events, tick(2), config)
    assert briefing.positions == (Position(KO, Decimal(1), None, None, None),)
    performance = briefing.performance
    assert performance.value is None
    assert performance.return_since_start is None
    assert performance.return_since_last_tick is None
    assert performance.drawdown is None
    assert performance.peak_value == Decimal(1000)


def test_the_first_tick_has_no_earlier_valuation_or_fills(config: ExperimentConfig) -> None:
    briefing = build_briefing(priced(1, [run_event("r", START, usd("1000"))]), tick(1), config)
    assert briefing.positions == ()
    assert briefing.last_fills is None
    assert briefing.performance == Performance(
        Decimal(1000), Decimal(1000), Decimal(0), None, Decimal(1000), Decimal(0)
    )


def test_a_tick_with_no_snapshot_cannot_be_briefed(config: ExperimentConfig) -> None:
    events = [run_event("r", START, usd("1000")), tick_event("r", tick(1), False)]
    with pytest.raises(LedgerError, match="no snapshot"):
        build_briefing(events, tick(1), config)
