"""Building a run's briefing for a tick from its ledger events.

The briefing is rebuilt from the ledger alone, so a resumed tick rebuilds the
same briefing it recorded the first time.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal

from stockpicker.core.config import ExperimentConfig
from stockpicker.core.timeutil import parse_instant
from stockpicker.core.types import Tick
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
    known = [v for _, v in totals if v is not None]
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
