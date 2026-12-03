from datetime import UTC, datetime
from decimal import Decimal, Inexact

import pytest

from stockpicker.broker.execute import Execution, RejectReason, Side, execute
from stockpicker.broker.rules import Rules
from stockpicker.core.types import (
    Money,
    PortfolioState,
    PriceSnapshot,
    Symbol,
    TargetWeightOrder,
    parse_symbol,
)

AAPL, IBM, KO, MSFT, XOM = (parse_symbol(s) for s in ("AAPL", "IBM", "KO", "MSFT", "XOM"))
UNIVERSE = frozenset({AAPL, IBM, KO, MSFT})
AS_OF = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
RULES = Rules(UNIVERSE, Decimal(5), Decimal("0.2"), fractional_shares=True)
OPEN_RULES = Rules(UNIVERSE, Decimal(5), Decimal(1), fractional_shares=True)


def d(text: str | int) -> Decimal:
    return Decimal(text)


def state(cash: str | int, **held: str | int) -> PortfolioState:
    return PortfolioState(Money(d(cash)), {Symbol(s): d(q) for s, q in held.items()})


def snapshot(**prices: str | int) -> PriceSnapshot:
    return PriceSnapshot(AS_OF, {Symbol(s): d(p) for s, p in prices.items()})


def target(symbol: Symbol, weight: str) -> TargetWeightOrder:
    return TargetWeightOrder(symbol, d(weight), f"why {symbol}")


def traded(result: Execution) -> list[tuple[str, Side, Decimal, Decimal, Decimal]]:
    return [
        (f.order.symbol, f.order.side, f.order.quantity, f.notional.amount, f.cost.amount)
        for f in result.fills
    ]


def reasons(result: Execution) -> list[tuple[str, RejectReason]]:
    return [(r.target.symbol, r.reason) for r in result.rejections]


def test_buys_from_cash_fill_at_the_snapshot_price_with_costs() -> None:
    result = execute(
        state(100_000),
        snapshot(AAPL=200, MSFT=400),
        [target(MSFT, "0.1"), target(AAPL, "0.2")],
        RULES,
    )
    assert traded(result) == [
        ("AAPL", Side.BUY, d(100), d(20_000), d(10)),
        ("MSFT", Side.BUY, d(25), d(10_000), d(5)),
    ]
    assert all(f.price == f.notional.amount / f.order.quantity for f in result.fills)
    assert result.orders == tuple(f.order for f in result.fills)
    assert result.portfolio == state(69_985, AAPL=100, MSFT=25)
    assert result.rejections == ()


def test_a_lower_weight_sells_down_and_the_proceeds_pay_the_cost() -> None:
    result = execute(state(80_000, AAPL=100), snapshot(AAPL=200), [target(AAPL, "0.05")], RULES)
    assert traded(result) == [("AAPL", Side.SELL, d(75), d(15_000), d("7.5"))]
    assert result.fills[0].cash_change == Money(d("14992.5"))
    assert result.portfolio == state("94992.5", AAPL=25)


def test_a_rebalance_sells_first_so_the_proceeds_fund_the_buys() -> None:
    result = execute(
        state(0, AAPL=100),
        snapshot(AAPL=100, KO=50),
        [target(KO, "0.5"), target(AAPL, "0")],
        OPEN_RULES,
    )
    assert traded(result) == [
        ("AAPL", Side.SELL, d(100), d(10_000), d(5)),
        ("KO", Side.BUY, d(100), d(5_000), d("2.5")),
    ]
    assert result.fills[1].cash_change == Money(d("-5002.5"))
    assert result.portfolio == state("4992.5", KO=100)


def test_fractional_quantities_round_down_and_cash_stays_exact() -> None:
    result = execute(state(1_000), snapshot(AAPL=3), [target(AAPL, "0.1")], RULES)
    assert traded(result) == [("AAPL", Side.BUY, d("33.333333"), d("99.999999"), d("0.0499999995"))]
    assert result.portfolio == state("899.9500010005", AAPL="33.333333")


def test_without_fractional_shares_quantities_are_whole() -> None:
    whole = Rules(UNIVERSE, Decimal(5), Decimal("0.2"), fractional_shares=False)
    result = execute(state(1_000), snapshot(AAPL=3), [target(AAPL, "0.1")], whole)
    assert result.portfolio == state("900.9505", AAPL=33)


def test_a_target_already_met_or_too_small_to_trade_places_no_order() -> None:
    result = execute(
        state(9_000, AAPL=10),
        snapshot(AAPL=100, KO=1_000_000_000, MSFT=100),
        [target(AAPL, "0.1"), target(KO, "0.000001"), target(MSFT, "0")],
        Rules(UNIVERSE, Decimal(5), Decimal("0.2"), fractional_shares=False),
    )
    assert result.orders == ()
    assert result.rejections == ()
    assert result.portfolio == state(9_000, AAPL=10)


def test_a_symbol_not_named_keeps_its_position() -> None:
    result = execute(
        state(10_000, KO=10, MSFT=5),
        snapshot(AAPL=100, KO=100, MSFT=200),
        [target(AAPL, "0.1"), target(MSFT, "0")],
        RULES,
    )
    assert result.portfolio.positions[KO] == 10
    assert MSFT not in result.portfolio.positions
    assert [f.order.symbol for f in result.fills] == ["MSFT", "AAPL"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (target(AAPL, "0.25"), RejectReason.OVER_POSITION_CAP),
        (target(AAPL, "-0.1"), RejectReason.NEGATIVE_WEIGHT),
        (target(XOM, "0.1"), RejectReason.UNKNOWN_SYMBOL),
        (target(IBM, "0.1"), RejectReason.NO_PRICE),
    ],
)
def test_a_target_breaking_a_constraint_is_rejected_and_the_rest_still_fill(
    bad: TargetWeightOrder, reason: RejectReason
) -> None:
    result = execute(state(10_000), snapshot(AAPL=100, MSFT=100), [bad, target(MSFT, "0.1")], RULES)
    assert reasons(result) == [(bad.symbol, reason)]
    assert result.rejections[0].target == bad
    assert result.rejections[0].detail
    assert traded(result) == [("MSFT", Side.BUY, d(10), d(1_000), d("0.5"))]


def test_a_symbol_named_twice_is_rejected_both_times() -> None:
    targets = [target(AAPL, "0.1"), target(MSFT, "0.1"), target(AAPL, "0.2")]
    result = execute(state(10_000), snapshot(AAPL=100, MSFT=100), targets, RULES)
    assert reasons(result) == [
        ("AAPL", RejectReason.DUPLICATE_SYMBOL),
        ("AAPL", RejectReason.DUPLICATE_SYMBOL),
    ]
    assert [f.order.symbol for f in result.fills] == ["MSFT"]


def test_weights_over_the_whole_value_reject_every_buy() -> None:
    result = execute(
        state(10_000),
        snapshot(AAPL=100, MSFT=100),
        [target(AAPL, "0.6"), target(MSFT, "0.6")],
        OPEN_RULES,
    )
    assert reasons(result) == [
        ("AAPL", RejectReason.WEIGHTS_OVER_TOTAL),
        ("MSFT", RejectReason.WEIGHTS_OVER_TOTAL),
    ]
    assert result.fills == ()
    assert result.portfolio == state(10_000)


def test_holdings_left_alone_count_towards_the_total_and_sells_still_fill() -> None:
    # Value 100,000: KO 50,000 left alone, plus targets of 60,000 is over the whole.
    result = execute(
        state(10_000, KO=500, MSFT=80),
        snapshot(AAPL=100, IBM=100, KO=100, MSFT=500),
        [target(AAPL, "0.2"), target(MSFT, "0.2"), target(IBM, "0.2")],
        RULES,
    )
    assert reasons(result) == [
        ("AAPL", RejectReason.WEIGHTS_OVER_TOTAL),
        ("IBM", RejectReason.WEIGHTS_OVER_TOTAL),
    ]
    assert "exceed the value 100000" in result.rejections[0].detail
    assert traded(result) == [("MSFT", Side.SELL, d(40), d(20_000), d(10))]
    assert result.portfolio == state(29_990, KO=500, MSFT=40)


def test_a_buy_the_remaining_cash_cannot_cover_is_rejected() -> None:
    result = execute(
        state(10_000),
        snapshot(AAPL=100, MSFT=100),
        [target(MSFT, "0.5"), target(AAPL, "0.5")],
        OPEN_RULES,
    )
    assert traded(result) == [("AAPL", Side.BUY, d(50), d(5_000), d("2.5"))]
    assert reasons(result) == [("MSFT", RejectReason.INSUFFICIENT_CASH)]
    assert result.rejections[0].detail == "needs 5002.5 with its cost; 4997.5 is left"
    assert result.portfolio == state("4997.5", AAPL=50)


def test_a_holding_with_no_price_rejects_every_target() -> None:
    held = state(10_000, IBM=5)
    result = execute(held, snapshot(AAPL=100), [target(AAPL, "0.1"), target(IBM, "0")], RULES)
    assert reasons(result) == [
        ("AAPL", RejectReason.UNPRICED_HOLDING),
        ("IBM", RejectReason.UNPRICED_HOLDING),
    ]
    assert "IBM" in result.rejections[0].detail
    assert result.fills == ()
    assert result.portfolio is held


def test_the_same_inputs_give_identical_results_whatever_the_target_order() -> None:
    portfolio = state(50_000, KO=100, MSFT=40)
    prices = snapshot(AAPL="187.43", IBM="201.07", KO="61.5", MSFT="415.2")
    targets = [
        target(AAPL, "0.2"),
        target(KO, "0"),
        target(MSFT, "0.15"),
        target(IBM, "0.25"),
        target(XOM, "0.1"),
    ]
    first = execute(portfolio, prices, targets, RULES)
    assert first == execute(portfolio, prices, targets, RULES)
    shuffled = execute(portfolio, prices, list(reversed(targets)), RULES)
    assert shuffled.fills == first.fills
    assert shuffled.portfolio == first.portfolio
    assert sorted(reasons(shuffled)) == sorted(reasons(first))


def test_arithmetic_that_would_round_money_fails_instead() -> None:
    long_price = "1." + "1" * 59
    with pytest.raises(Inexact):
        execute(state(10_000), snapshot(AAPL=long_price), [target(AAPL, "0.1")], RULES)
