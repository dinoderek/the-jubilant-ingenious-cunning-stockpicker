"""Executes one tick's target weights at the tick's price snapshot, or at its opening prices.

The broker is pure: the same portfolio, snapshot, targets and rules always
give the same fills and rejections. The order the targets are listed in
changes no fill; rejections come back in that order. Recording the result is
the caller's job.

- A weight is a fraction of the portfolio's value at the snapshot, before
  trading. Holdings no target names are left alone.
- Each target is screened on its own, and rejected with the first reason that
  applies; the rest still trade.
- Then the set: if the passed weights come to more than 1, every target that
  would buy is rejected as over the total. If they fit but the holdings they
  leave alone take the room, every buy is rejected as unaffordable. Sells
  still trade. Nothing is scaled to fit.
- A trade's cost comes out of its weight's change. Sells fill first, in
  symbol order: a sell frees, net of cost, at least its gap to the target, so
  its quantity rounds up to the share step, capped at the holding; a target of
  zero sells it all. Then buys fill, in symbol order, each spending, cost
  included, at most its gap, so its quantity rounds down. A capped sale frees
  less than its gap by its cost; that shortfall comes off the buys in
  proportion to their gaps, so targets coming to the whole value always fill.
- Every fill is at exactly the snapshot price. A trade costs its notional
  value times the cost rate, paid in cash. Money is never rounded, so snapshot
  prices may have at most `MAX_PRICE_PLACES` decimal places.
- `execute_at_open` does the same at a tick's opening prices, which stand in for
  the snapshot: weights are fractions of the value at the opens, and a symbol
  with none is rejected as `NO_OPENING_PRICE` while the rest trade. A holding
  with no opening price has no value at the open, so every target is rejected
  as an unpriced holding.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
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
    NO_OPENING_PRICE = "no_opening_price"
    UNPRICED_HOLDING = "unpriced_holding"
    WEIGHTS_OVER_TOTAL = "weights_over_total"
    INSUFFICIENT_CASH = "insufficient_cash"


@dataclass(frozen=True)
class _Basis:
    """Which prices a tick fills at: what a symbol lacking one is rejected as, and how the
    rejections read."""

    missing: RejectReason
    no_price: str
    unpriced: str


_SNAPSHOT = _Basis(
    RejectReason.NO_PRICE,
    "{symbol} has no price in the tick's snapshot",
    "no snapshot price for holdings {symbols}, so no value",
)
_OPEN = _Basis(
    RejectReason.NO_OPENING_PRICE,
    "{symbol} has no opening price in the tick's fill prices",
    "no opening price for holdings {symbols}, so no value at the open",
)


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
    """One tick's result: the fills, the rejections and the portfolio after."""

    fills: tuple[Fill, ...]
    rejections: tuple[Rejection, ...]
    portfolio: PortfolioState

    @property
    def orders(self) -> tuple[Order, ...]:
        """The orders placed: every one fills in full, so each is its fill's order."""
        return tuple(f.order for f in self.fills)


def execute(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    targets: Sequence[TargetWeightOrder],
    rules: Rules,
) -> Execution:
    """Turns target weights into orders and fills them at the snapshot (module docstring)."""
    return _execute(portfolio, snapshot, targets, rules, _SNAPSHOT)


def execute_at_open(
    portfolio: PortfolioState,
    opens: Mapping[Symbol, Decimal],
    session_open: datetime,
    targets: Sequence[TargetWeightOrder],
    rules: Rules,
) -> Execution:
    """Turns target weights into orders and fills them at the opening prices of the session
    that opened at `session_open` (module docstring); a symbol absent from `opens` has none."""
    return _execute(portfolio, PriceSnapshot(session_open, opens), targets, rules, _OPEN)


def _execute(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    targets: Sequence[TargetWeightOrder],
    rules: Rules,
    basis: _Basis,
) -> Execution:
    _check_places(snapshot)
    unpriced = sorted(s for s in portfolio.positions if s not in snapshot.prices)
    if unpriced:
        detail = basis.unpriced.format(symbols=", ".join(unpriced))
        reject_all = (Rejection(t, RejectReason.UNPRICED_HOLDING, detail) for t in targets)
        return Execution((), tuple(reject_all), portfolio)
    rejected: dict[int, Rejection] = {}
    passed = _screen(targets, snapshot, rules, rejected, basis)
    with localcontext(_SIZING):
        sells, gaps = _plan(portfolio, snapshot, passed, rules, rejected)
    book = _Book(portfolio, snapshot, rules)
    for order in sells:
        book.fill(order)
    for order in _buys(gaps, book.cash.amount, snapshot, rules):
        book.fill(order)
    rejections = tuple(rejected[i] for i in sorted(rejected))
    return Execution(tuple(book.fills), rejections, book.state())


def _check_places(snapshot: PriceSnapshot) -> None:
    for symbol, price in sorted(snapshot.prices.items()):
        if _places(price) > MAX_PRICE_PLACES:
            places = MAX_PRICE_PLACES
            raise ValueError(f"{symbol} price {price} has more than {places} decimal places")


def _places(number: Decimal) -> int:
    """Decimal places without trailing zeros, counted from the digits so nothing rounds."""
    _, digits, exponent = number.as_tuple()
    text = "".join(map(str, digits))
    # Snapshot prices are finite, so the exponent is a number.
    return max(0, -(int(exponent) + len(text) - len(text.rstrip("0"))))


def _screen(
    targets: Sequence[TargetWeightOrder],
    snapshot: PriceSnapshot,
    rules: Rules,
    rejected: dict[int, Rejection],
    basis: _Basis,
) -> dict[int, TargetWeightOrder]:
    counts = Counter(t.symbol for t in targets)
    passed: dict[int, TargetWeightOrder] = {}
    for index, target in enumerate(targets):
        problem = _problem(target, counts[target.symbol], snapshot, rules, basis)
        if problem is None:
            passed[index] = target
        else:
            rejected[index] = Rejection(target, *problem)
    return passed


def _problem(
    target: TargetWeightOrder, named: int, snapshot: PriceSnapshot, rules: Rules, basis: _Basis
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
        return basis.missing, basis.no_price.format(symbol=symbol)
    return None


def _plan(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    passed: Mapping[int, TargetWeightOrder],
    rules: Rules,
    rejected: dict[int, Rejection],
) -> tuple[list[Order], list[tuple[TargetWeightOrder, Decimal]]]:
    """The sell orders, and each buy's gap to its target, both in symbol order."""
    value = portfolio.value(snapshot).amount
    blocked = _blocked(portfolio, snapshot, passed.values(), value)
    sells: list[Order] = []
    gaps: list[tuple[TargetWeightOrder, Decimal]] = []
    for index, target in passed.items():
        held = portfolio.positions.get(target.symbol, Decimal(0))
        gap = target.weight * value - held * snapshot.prices[target.symbol]
        if gap > 0 and blocked is not None:
            rejected[index] = Rejection(target, *blocked)
        elif gap > 0:
            gaps.append((target, gap))
        elif gap < 0:
            sells.extend(_sell(target, held, -gap, snapshot, rules))
    return sorted(sells, key=lambda o: o.symbol), sorted(gaps, key=lambda g: g[0].symbol)


def _blocked(
    portfolio: PortfolioState,
    snapshot: PriceSnapshot,
    targets: Iterable[TargetWeightOrder],
    value: Decimal,
) -> tuple[RejectReason, str] | None:
    """Why the set's buys cannot all be met, or None if they can."""
    weights = {t.symbol: t.weight for t in targets}
    total = sum(weights.values(), Decimal(0))
    if total > 1:
        return RejectReason.WEIGHTS_OVER_TOTAL, f"the weights come to {total}, over 1"
    left_alone = sum(
        (q * snapshot.prices[s] for s, q in portfolio.positions.items() if s not in weights),
        Decimal(0),
    )
    if total * value + left_alone <= value:
        return None
    return RejectReason.INSUFFICIENT_CASH, (
        f"targets {_tidy(total * value)} plus holdings left alone {left_alone} exceed the value"
        f" {value}, so cash and sales cannot fund the buys"
    )


def _sell(
    target: TargetWeightOrder, held: Decimal, gap: Decimal, snapshot: PriceSnapshot, rules: Rules
) -> list[Order]:
    """The sell freeing at least `gap` net of cost, capped at the holding; empty if none."""
    unit = snapshot.prices[target.symbol] * (1 - rules.cost_rate)
    wanted = _shares(gap, unit, rules.quantity_step, ROUND_UP)
    quantity = held if target.weight == 0 else min(held, wanted)
    return [Order(target, Side.SELL, quantity)] if quantity > 0 else []


def _buys(
    gaps: Sequence[tuple[TargetWeightOrder, Decimal]],
    cash: Decimal,
    snapshot: PriceSnapshot,
    rules: Rules,
) -> list[Order]:
    """Buy orders spending at most each gap, cut pro rata when the cash falls short."""
    if not gaps:
        return []
    with localcontext(Context(prec=60, rounding=ROUND_DOWN)):
        share = min(Decimal(1), max(Decimal(0), cash) / sum(g for _, g in gaps))
        orders: list[Order] = []
        for target, gap in gaps:
            unit = snapshot.prices[target.symbol] * (1 + rules.cost_rate)
            quantity = _shares(gap * share, unit, rules.quantity_step, ROUND_DOWN)
            if quantity > 0:
                orders.append(Order(target, Side.BUY, quantity))
        return orders


def _shares(amount: Decimal, unit: Decimal, step: Decimal, rounding: str) -> Decimal:
    """`amount` over the cash per share, rounded to the share step in one direction."""
    with localcontext(Context(prec=60, rounding=rounding)):
        return _tidy((amount / unit).quantize(step))


def _tidy(number: Decimal) -> Decimal:
    """The same value without trailing zeros, so 50.000000 reads 50, never in exponent form."""
    return number.quantize(Decimal(1)) if number == number.to_integral() else number.normalize()


class _Book:
    """The cash, positions and fills as orders fill."""

    def __init__(self, portfolio: PortfolioState, snapshot: PriceSnapshot, rules: Rules) -> None:
        self.cash = portfolio.cash
        self.positions = dict(portfolio.positions)
        self.fills: list[Fill] = []
        self._snapshot = snapshot
        self._rules = rules

    def fill(self, order: Order) -> None:
        with localcontext(_EXACT):
            price = self._snapshot.prices[order.symbol]
            notional = Money(_tidy(order.quantity * price), self.cash.currency)
            cost = Money(_tidy(notional.amount * self._rules.cost_rate), self.cash.currency)
            fill = Fill(order, price, notional, cost)
            self.cash = self.cash + fill.cash_change
            sign = 1 if order.side is Side.BUY else -1
            held = self.positions.get(order.symbol, Decimal(0))
            self.positions[order.symbol] = held + sign * order.quantity
            self.fills.append(fill)

    def state(self) -> PortfolioState:
        with localcontext(_EXACT):
            held = {s: q for s, q in sorted(self.positions.items()) if q != 0}
            return PortfolioState(Money(_tidy(self.cash.amount), self.cash.currency), held)
