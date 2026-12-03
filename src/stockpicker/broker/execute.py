"""Executes one tick's target weights at the tick's price snapshot.

The broker is pure: the same portfolio, snapshot, targets and rules always
give the same orders, fills and rejections. The order the targets are listed
in changes no order or fill; rejections come back in that order. Recording
the result is the caller's job.

- A weight is a fraction of the portfolio's value at the snapshot, before
  trading. Holdings no target names are left alone.
- Each target is screened on its own, and rejected with the first reason that
  applies; the rest still trade.
- If the targets that pass, plus the holdings they leave alone, come to more
  than the whole value, every target that would buy is rejected and the
  others still trade. Nothing is scaled.
- A trade's cost comes out of its weight's change: a buy spends, cost
  included, at most the gap between its target and its holding, and a sell
  frees, net of cost, at least that gap. So a buy quantity rounds down and a
  sell quantity up, to the share step, and targets coming to the whole value
  stay affordable. A target of zero sells the whole holding.
- Sells fill before buys, each in symbol order, so sales fund purchases. A
  buy the cash left cannot cover is rejected: only a sell capped at its whole
  holding frees less than its gap.
- Every fill is at exactly the snapshot price. A trade costs its notional
  value times the cost rate, paid in cash. Money is never rounded, so snapshot
  prices may have at most `MAX_PRICE_PLACES` decimal places.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Context, Decimal, Inexact, localcontext
from enum import StrEnum

from stockpicker.broker.rules import Rules
from stockpicker.core.types import (
    Money,
    PortfolioState,
    PriceSnapshot,
    Symbol,
    TargetWeightOrder,
)

MAX_PRICE_PLACES = 8
# Sizing trades may round; filling them may not. With bounded price places,
# 60 digits keep sums and products of prices, quantities and money exact, and
# the trap makes any rounding while filling an error, not a drift.
_SIZING = Context(prec=60)
_EXACT = Context(prec=60, traps=[Inexact])


class RejectReason(StrEnum):
    """Why a target weight did not trade."""

    UNKNOWN_SYMBOL = "unknown_symbol"
    DUPLICATE_SYMBOL = "duplicate_symbol"
    NEGATIVE_WEIGHT = "negative_weight"
    OVER_POSITION_CAP = "over_position_cap"
    NO_PRICE = "no_price"
    UNPRICED_HOLDING = "unpriced_holding"
    WEIGHTS_OVER_TOTAL = "weights_over_total"
    INSUFFICIENT_CASH = "insufficient_cash"


class Side(StrEnum):
    """Whether an order buys or sells."""

    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Rejection:
    """A target weight that did not trade, with its reason code and a readable detail."""

    target: TargetWeightOrder
    reason: RejectReason
    detail: str


@dataclass(frozen=True)
class Order:
    """A market order for a positive quantity of shares, derived from one target weight."""

    target: TargetWeightOrder
    side: Side
    quantity: Decimal

    @property
    def symbol(self) -> Symbol:
        """The symbol traded."""
        return self.target.symbol


@dataclass(frozen=True)
class Fill:
    """An order filled at the snapshot price, with its notional value and its cost."""

    order: Order
    price: Decimal
    notional: Money
    cost: Money

    @property
    def cash_change(self) -> Money:
        """What the fill does to cash: proceeds less cost for a sell, minus both for a buy."""
        if self.order.side is Side.SELL:
            return self.notional - self.cost
        return self.notional.scaled(Decimal(-1)) - self.cost


@dataclass(frozen=True)
class Execution:
    """One tick's result: the orders, their fills, the rejections and the portfolio after."""

    orders: tuple[Order, ...]
    fills: tuple[Fill, ...]
    rejections: tuple[Rejection, ...]
    portfolio: PortfolioState


def execute(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    targets: Sequence[TargetWeightOrder],
    rules: Rules,
) -> Execution:
    """Turns target weights into orders and fills them at the snapshot (module docstring)."""
    _check_places(snapshot)
    unpriced = sorted(s for s in portfolio.positions if s not in snapshot.prices)
    if unpriced:
        detail = f"no snapshot price for holdings {', '.join(unpriced)}, so no value"
        reject_all = (Rejection(t, RejectReason.UNPRICED_HOLDING, detail) for t in targets)
        return Execution((), (), tuple(reject_all), portfolio)
    rejected: dict[int, Rejection] = {}
    passed = _screen(targets, snapshot, rules, rejected)
    with localcontext(_SIZING):
        orders = _orders(portfolio, snapshot, passed, rules, rejected)
    with localcontext(_EXACT):
        book = _Book(portfolio)
        fills = [book.fill(o, snapshot, rules, rejected) for o in orders]
        done = [f for f in fills if f is not None]
        return Execution(
            orders=tuple(f.order for f in done),
            fills=tuple(done),
            rejections=tuple(rejected[i] for i in sorted(rejected)),
            portfolio=book.state(),
        )


def _check_places(snapshot: PriceSnapshot) -> None:
    for symbol, price in sorted(snapshot.prices.items()):
        exponent = price.normalize().as_tuple().exponent
        if isinstance(exponent, int) and exponent < -MAX_PRICE_PLACES:
            places = MAX_PRICE_PLACES
            raise ValueError(f"{symbol} price {price} has more than {places} decimal places")


def _screen(
    targets: Sequence[TargetWeightOrder],
    snapshot: PriceSnapshot,
    rules: Rules,
    rejected: dict[int, Rejection],
) -> dict[int, TargetWeightOrder]:
    counts = Counter(t.symbol for t in targets)
    passed: dict[int, TargetWeightOrder] = {}
    for index, target in enumerate(targets):
        problem = _problem(target, counts[target.symbol], snapshot, rules)
        if problem is None:
            passed[index] = target
        else:
            rejected[index] = Rejection(target, *problem)
    return passed


def _problem(
    target: TargetWeightOrder, named: int, snapshot: PriceSnapshot, rules: Rules
) -> tuple[RejectReason, str] | None:
    symbol, weight = target.symbol, target.weight
    if symbol not in rules.universe:
        return RejectReason.UNKNOWN_SYMBOL, f"{symbol} is not in the experiment's universe"
    if named > 1:
        return RejectReason.DUPLICATE_SYMBOL, f"{symbol} is named {named} times"
    if weight < 0:
        return RejectReason.NEGATIVE_WEIGHT, f"weight {weight} is negative; shorting is not allowed"
    if weight > rules.max_position_weight:
        cap = rules.max_position_weight
        return RejectReason.OVER_POSITION_CAP, f"weight {weight} is over the position cap {cap}"
    if symbol not in snapshot.prices:
        return RejectReason.NO_PRICE, f"{symbol} has no price in the tick's snapshot"
    return None


def _orders(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    passed: Mapping[int, TargetWeightOrder],
    rules: Rules,
    rejected: dict[int, Rejection],
) -> list[tuple[int, Order]]:
    """The orders the passed targets need: sells, then buys, each in symbol order."""
    value = portfolio.value(snapshot).amount
    over_total = _over_total(portfolio, snapshot, passed.values(), value)
    orders: list[tuple[int, Order]] = []
    for index, target in passed.items():
        held = portfolio.positions.get(target.symbol, Decimal(0))
        order = _order(target, held, snapshot, value, rules)
        if order is None:
            continue
        if over_total is not None and order.side is Side.BUY:
            rejected[index] = Rejection(target, RejectReason.WEIGHTS_OVER_TOTAL, over_total)
            continue
        orders.append((index, order))
    return sorted(orders, key=lambda item: (item[1].side is Side.BUY, item[1].symbol))


def _over_total(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    targets: Iterable[TargetWeightOrder],
    value: Decimal,
) -> str | None:
    """Why the targets plus the holdings they leave alone exceed the value, or None if not."""
    weights = {t.symbol: t.weight for t in targets}
    planned = sum(weights.values(), Decimal(0)) * value
    left_alone = sum(
        (q * snapshot.prices[s] for s, q in portfolio.positions.items() if s not in weights),
        Decimal(0),
    )
    if planned + left_alone <= value:
        return None
    return f"targets {planned} plus holdings left alone {left_alone} exceed the value {value}"


def _order(
    target: TargetWeightOrder, held: Decimal, snapshot: PriceSnapshot, value: Decimal, rules: Rules
) -> Order | None:
    price = snapshot.prices[target.symbol]
    if target.weight == 0:
        return Order(target, Side.SELL, held) if held > 0 else None
    gap = target.weight * value - held * price
    step, rate = rules.quantity_step, rules.cost_rate
    if gap > 0:
        quantity, side = _shares(gap, price * (1 + rate), step, ROUND_DOWN), Side.BUY
    else:
        quantity, side = min(held, _shares(-gap, price * (1 - rate), step, ROUND_UP)), Side.SELL
    return None if quantity == 0 else Order(target, side, quantity)


def _shares(amount: Decimal, unit: Decimal, step: Decimal, rounding: str) -> Decimal:
    """`amount` over the cash per share, rounded to the share step in one direction."""
    with localcontext(Context(prec=60, rounding=rounding)):
        return _tidy((amount / unit).quantize(step))


def _tidy(number: Decimal) -> Decimal:
    """The same value without trailing zeros, so 50.000000 reads 50, never in exponent form."""
    return number.quantize(Decimal(1)) if number == number.to_integral() else number.normalize()


class _Book:
    """The cash and positions as fills land."""

    def __init__(self, portfolio: PortfolioState) -> None:
        self.cash = portfolio.cash
        self.positions = dict(portfolio.positions)

    def fill(
        self,
        item: tuple[int, Order],
        snapshot: PriceSnapshot,
        rules: Rules,
        rejected: dict[int, Rejection],
    ) -> Fill | None:
        index, order = item
        price = snapshot.prices[order.symbol]
        notional = Money(_tidy(order.quantity * price), self.cash.currency)
        cost = Money(_tidy(notional.amount * rules.cost_rate), self.cash.currency)
        fill = Fill(order, price, notional, cost)
        after = self.cash + fill.cash_change
        if order.side is Side.BUY and after.amount < 0:
            needed = fill.notional + fill.cost
            detail = f"needs {needed.amount} with its cost; {self.cash.amount} is left"
            rejected[index] = Rejection(order.target, RejectReason.INSUFFICIENT_CASH, detail)
            return None
        self.cash = after
        sign = 1 if order.side is Side.BUY else -1
        self.positions[order.symbol] = (
            self.positions.get(order.symbol, Decimal(0)) + sign * order.quantity
        )
        return fill

    def state(self) -> PortfolioState:
        held = {s: q for s, q in sorted(self.positions.items()) if q != 0}
        return PortfolioState(Money(_tidy(self.cash.amount), self.cash.currency), held)
