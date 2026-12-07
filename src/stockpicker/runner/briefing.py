"""Building a run's briefing for a tick from its ledger events.

The briefing is rebuilt from the ledger alone, so a resumed tick rebuilds the
same briefing it recorded the first time.

`package_briefing` is the briefing of a tick whose inputs come from a package: its
instant is the tick's, its prices the package's last closes, and its universe the
package's served members plus the symbols the run holds that the package still serves.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal

from stockpicker.collector.inputs import PackageInputs
from stockpicker.core.config import ExperimentConfig, Portfolio
from stockpicker.core.timeutil import parse_instant
from stockpicker.core.types import PortfolioState, Symbol, Tick
from stockpicker.ledger.events import (
    FILL,
    SNAPSHOT,
    VALUATION,
    Event,
    Fill,
    LedgerError,
    read_money,
)
from stockpicker.ledger.replay import RunState, replay
from stockpicker.pickers.briefing import (
    Briefing,
    Constraints,
    LastFills,
    PastFill,
    Performance,
    Position,
)

RATIO_PLACE = Decimal("0.000001")


def build_briefing(events: Sequence[Event], tick: Tick, config: ExperimentConfig) -> Briefing:
    """The briefing for `tick` from the run's events up to its pre-trade valuation.

    `events` are the run's events in ledger order, through this tick's valuation and
    none of this tick's fills.
    """
    state = replay(events)
    snapshot = next((e for e in events if e.tick == tick.sequence and e.kind == SNAPSHOT), None)
    if snapshot is None:
        raise LedgerError(f"run {state.run} tick {tick.sequence}: no snapshot to brief from")
    portfolio = config.portfolio
    return Briefing(
        run=state.run,
        tick=tick.sequence,
        now=tick.as_of,
        prices_as_of=parse_instant(str(snapshot.data["as_of"])),
        next_tick=tick.next_due,
        currency=state.portfolio.cash.currency,
        cash=state.portfolio.cash.amount,
        positions=_positions(state),
        last_fills=_last_fills(events, tick.sequence),
        performance=_performance(events, tick.sequence),
        constraints=Constraints(
            universe=config.universe.symbols,
            long_only=portfolio.long_only,
            fractional_shares=portfolio.fractional_shares,
            max_position_weight=portfolio.max_position_weight,
            trade_cost_bps=portfolio.trade_cost_bps,
        ),
    )


def _positions(state: RunState) -> tuple[Position, ...]:
    total = state.value
    positions: list[Position] = []
    for symbol, quantity in sorted(state.portfolio.positions.items()):
        price = state.marks.get(symbol)
        value = None if price is None else quantity * price
        weight = None if value is None or total is None else _ratio(value, total.amount)
        positions.append(Position(symbol, quantity, price, value, weight))
    return tuple(positions)


def _last_fills(events: Sequence[Event], before: int) -> LastFills | None:
    fills = [e for e in events if e.kind == FILL and e.tick < before]
    if not fills:
        return None
    latest = fills[-1].tick
    read = [Fill.from_data(e.data) for e in fills if e.tick == latest]
    return LastFills(
        latest, tuple(PastFill(f.symbol, f.quantity, f.price, f.cost.amount) for f in read)
    )


def _performance(events: Sequence[Event], tick: int) -> Performance:
    start = read_money(events[0].data, "starting_cash").amount  # replay checked it is the run's
    totals = [
        (e.tick, None if e.data.get("total") is None else read_money(e.data, "total").amount)
        for e in events
        if e.kind == VALUATION and e.tick <= tick
    ]
    value = next((v for t, v in totals if t == tick), None)
    earlier = [v for t, v in totals if t < tick and v is not None]
    return _performance_of(start, value, earlier)


def _performance_of(
    start: Decimal, value: Decimal | None, earlier: Sequence[Decimal]
) -> Performance:
    """The performance of a run that started at `start`, was worth `earlier` at its earlier
    valuations (oldest first, those known), and is worth `value` now (None if unknown)."""
    known = [*earlier, *([] if value is None else [value])]
    peak = max(known, default=None)
    return Performance(
        starting_value=start,
        value=value,
        return_since_start=None if value is None else _ratio(value, start) - 1,
        return_since_last_tick=None
        if value is None or not earlier
        else _ratio(value, earlier[-1]) - 1,
        peak_value=peak,
        drawdown=None if value is None or peak is None else _ratio(value, peak) - 1,
    )


def _ratio(part: Decimal, whole: Decimal) -> Decimal:
    return (part / whole).quantize(RATIO_PLACE, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class RunSituation:
    """What a run brings to a tick that a package does not hold: where it stands, and how
    it got there. `earlier_values` are its earlier valuations, oldest first, those known."""

    run: str
    tick: int
    next_tick: datetime
    portfolio: PortfolioState
    starting_value: Decimal
    earlier_values: tuple[Decimal, ...] = ()
    last_fills: LastFills | None = None


def package_briefing(
    inputs: PackageInputs, situation: RunSituation, portfolio_rules: Portfolio
) -> Briefing:
    """The briefing of a run at the tick a package serves, valued at the package's last
    closes; `portfolio_rules` are the experiment's portfolio settings."""
    held = situation.portfolio.positions
    instant = inputs.package.instant
    prices = inputs.prices.prices
    value = (
        situation.portfolio.value(inputs.prices).amount if all(s in prices for s in held) else None
    )
    positions = []
    for symbol, quantity in sorted(held.items()):
        price = prices.get(symbol)
        worth = None if price is None else quantity * price
        weight = None if worth is None or value is None else _ratio(worth, value)
        positions.append(Position(symbol, quantity, price, worth, weight))
    members = {s for s in inputs.symbols if s not in inputs.package.held}
    universe: tuple[Symbol, ...] = tuple(s for s in inputs.symbols if s in members or s in held)
    return Briefing(
        run=situation.run,
        tick=situation.tick,
        now=instant,
        prices_as_of=instant,
        next_tick=situation.next_tick,
        currency=situation.portfolio.cash.currency,
        cash=situation.portfolio.cash.amount,
        positions=tuple(positions),
        last_fills=situation.last_fills,
        performance=_performance_of(situation.starting_value, value, situation.earlier_values),
        constraints=Constraints(
            universe=universe,
            long_only=portfolio_rules.long_only,
            fractional_shares=portfolio_rules.fractional_shares,
            max_position_weight=portfolio_rules.max_position_weight,
            trade_cost_bps=portfolio_rules.trade_cost_bps,
        ),
    )
