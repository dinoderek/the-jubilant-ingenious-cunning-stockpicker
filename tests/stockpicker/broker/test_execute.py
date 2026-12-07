from datetime import UTC, datetime
from decimal import Decimal, Inexact

import pytest

from stockpicker.broker.execute import Execution, RejectReason, Side, execute, execute_at_open
from stockpicker.broker.rules import Rules
from stockpicker.core.types import (
    Money,
    PortfolioState,
    PriceSnapshot,
    Symbol,
    TargetWeightOrder,
    parse_symbol,
)

AAPL, IBM, JNJ, KO, MSFT, PG, XOM = (
    parse_symbol(s) for s in ("AAPL", "IBM", "JNJ", "KO", "MSFT", "PG", "XOM")
)
UNIVERSE = frozenset({AAPL, IBM, JNJ, KO, MSFT, PG})
AS_OF = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
RULES = Rules(UNIVERSE, Decimal(5), Decimal("0.2"), fractional_shares=True)
OPEN_RULES = Rules(UNIVERSE, Decimal(5), Decimal(1), fractional_shares=True)
WHOLE_RULES = Rules(UNIVERSE, Decimal(5), Decimal("0.2"), fractional_shares=False)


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


def sides(result: Execution) -> list[tuple[str, Side]]:
    return [(f.order.symbol, f.order.side) for f in result.fills]


def reasons(result: Execution) -> list[tuple[str, RejectReason]]:
    return [(r.target.symbol, r.reason) for r in result.rejections]


def test_a_buy_spends_its_weight_with_the_cost_inside_it() -> None:
    # Value 100,050: AAPL's 0.2 is 20,010, which buys 100 shares at 200 plus 10 of cost.
    result = execute(
        state(100_050),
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
    assert result.portfolio == state(70_035, AAPL=100, MSFT=25)
    assert result.rejections == ()


def test_a_sell_frees_its_weight_net_of_the_cost() -> None:
    # Value 100,150: AAPL holds 20,000 against a target of 5,007.5, so 14,992.5 must be freed.
    result = execute(state(80_150, AAPL=100), snapshot(AAPL=200), [target(AAPL, "0.05")], RULES)
    assert traded(result) == [("AAPL", Side.SELL, d(75), d(15_000), d("7.5"))]
    assert result.fills[0].cash_change == Money(d("14992.5"))
    assert result.portfolio == state("95142.5", AAPL=25)


def test_a_rebalance_sells_first_so_the_proceeds_fund_the_buys() -> None:
    result = execute(
        state(0, AAPL=100),
        snapshot(AAPL=100, KO=50),
        [target(KO, "0.50025"), target(AAPL, "0")],
        OPEN_RULES,
    )
    assert traded(result) == [
        ("AAPL", Side.SELL, d(100), d(10_000), d(5)),
        ("KO", Side.BUY, d(100), d(5_000), d("2.5")),
    ]
    assert result.fills[1].cash_change == Money(d("-5002.5"))
    assert result.portfolio == state("4992.5", KO=100)


def test_a_fractional_buy_rounds_down_and_cash_stays_exact() -> None:
    result = execute(state(1_000), snapshot(AAPL=3), [target(AAPL, "0.1")], RULES)
    assert traded(result) == [("AAPL", Side.BUY, d("33.316674"), d("99.950022"), d("0.049975011"))]
    assert result.portfolio == state("900.000002989", AAPL="33.316674")


def test_a_fractional_sell_rounds_up_so_it_frees_the_whole_gap() -> None:
    result = execute(state(970, AAPL=10), snapshot(AAPL=3), [target(AAPL, "0.01")], RULES)
    assert traded(result) == [("AAPL", Side.SELL, d("6.670002"), d("20.010006"), d("0.010005003"))]
    assert result.portfolio == state("990.000000997", AAPL="3.329998")


def test_without_fractional_shares_quantities_are_whole() -> None:
    result = execute(state(1_000), snapshot(AAPL=3), [target(AAPL, "0.1")], WHOLE_RULES)
    assert result.portfolio == state("900.9505", AAPL=33)


def test_weights_coming_to_the_whole_value_all_fill_from_cash() -> None:
    names = (AAPL, IBM, JNJ, KO, MSFT)
    prices = snapshot(AAPL="187.43", IBM="201.07", JNJ="155.9", KO="61.5", MSFT="415.2")
    result = execute(state(100_000), prices, [target(s, "0.2") for s in names], RULES)
    assert result.rejections == ()
    assert [f.order.symbol for f in result.fills] == list(names)
    assert d(0) <= result.portfolio.cash.amount < d("0.01")


def test_a_rebalance_to_the_whole_value_all_fills() -> None:
    result = execute(
        state(0, AAPL=100, KO=100),
        snapshot(AAPL=100, KO=50, MSFT=30),
        [target(AAPL, "0.4"), target(KO, "0.3"), target(MSFT, "0.3")],
        OPEN_RULES,
    )
    assert result.rejections == ()
    assert sides(result) == [("AAPL", Side.SELL), ("KO", Side.SELL), ("MSFT", Side.BUY)]
    assert d(0) <= result.portfolio.cash.amount < d("0.01")


def test_a_fully_invested_swap_fills_the_cost_of_the_sale_coming_off_the_buy() -> None:
    held = ("AAPL", "IBM", "JNJ", "KO", "MSFT")
    result = execute(
        state(0, **dict.fromkeys(held, 100)),
        snapshot(**dict.fromkeys((*held, "PG"), 100)),
        [target(AAPL, "0")] + [target(s, "0.2") for s in (IBM, JNJ, KO, MSFT, PG)],
        RULES,
    )
    assert result.rejections == ()
    assert traded(result) == [
        ("AAPL", Side.SELL, d(100), d(10_000), d(5)),
        ("PG", Side.BUY, d("99.900049"), d("9990.0049"), d("4.99500245")),
    ]
    assert result.portfolio.cash == Money(d("0.00009755"))


def test_a_target_already_met_or_too_small_to_trade_places_no_order() -> None:
    result = execute(
        state(9_000, AAPL=10),
        snapshot(AAPL=100, KO=1_000_000_000, MSFT=100),
        [target(AAPL, "0.1"), target(KO, "0.000001"), target(MSFT, "0")],
        WHOLE_RULES,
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
    assert sides(result) == [("MSFT", Side.SELL), ("AAPL", Side.BUY)]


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
    assert sides(result) == [("MSFT", Side.BUY)]


def test_a_symbol_named_twice_is_rejected_both_times() -> None:
    targets = [target(AAPL, "0.1"), target(MSFT, "0.1"), target(AAPL, "0.2")]
    result = execute(state(10_000), snapshot(AAPL=100, MSFT=100), targets, RULES)
    assert reasons(result) == [
        ("AAPL", RejectReason.DUPLICATE_SYMBOL),
        ("AAPL", RejectReason.DUPLICATE_SYMBOL),
    ]
    assert sides(result) == [("MSFT", Side.BUY)]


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
    assert result.rejections[0].detail == "the weights come to 1.2, over 1"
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
        ("AAPL", RejectReason.INSUFFICIENT_CASH),
        ("IBM", RejectReason.INSUFFICIENT_CASH),
    ]
    assert result.rejections[0].detail == (
        "targets 60000 plus holdings left alone 50000 exceed the value 100000,"
        " so cash and sales cannot fund the buys"
    )
    assert sides(result) == [("MSFT", Side.SELL)]
    assert result.portfolio.positions[KO] == 500


def test_a_capped_sale_frees_less_than_its_gap_and_the_buys_absorb_it() -> None:
    # Selling all of AAPL frees 999.5, less than its 999.9 gap; KO spends the 999.5.
    result = execute(
        state(0, AAPL=10),
        snapshot(AAPL=100, KO=100),
        [target(KO, "0.9999"), target(AAPL, "0.0001")],
        OPEN_RULES,
    )
    assert traded(result) == [
        ("AAPL", Side.SELL, d(10), d(1_000), d("0.5")),
        ("KO", Side.BUY, d("9.990004"), d("999.0004"), d("0.4995002")),
    ]
    assert result.rejections == ()
    assert result.portfolio == state("0.0000998", KO="9.990004")


@pytest.mark.parametrize("quantity", ["5", "0"])
def test_a_holding_with_no_price_rejects_every_target(quantity: str) -> None:
    held = state(10_000, IBM=quantity)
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
    assert reasons(shuffled) == list(reversed(reasons(first)))


def test_a_snapshot_price_with_too_many_places_is_refused() -> None:
    eight = execute(state(1_000), snapshot(AAPL="1.123456780000"), [], RULES)
    assert eight.portfolio == state(1_000)
    with pytest.raises(ValueError, match=r"AAPL price 1\.123456789 has more than 8 decimal"):
        execute(state(1_000), snapshot(AAPL="1.123456789"), [], RULES)
    with pytest.raises(ValueError, match="more than 8 decimal places"):
        execute(state(1_000), snapshot(AAPL="1." + "0" * 29 + "1"), [], RULES)


def test_a_fill_that_would_round_money_fails_instead() -> None:
    sixty_digits = "9" * 12 + "." + "9" * 48
    with pytest.raises(Inexact):
        execute(state(sixty_digits, AAPL=1), snapshot(AAPL=1), [target(AAPL, "0")], RULES)


def opens(**prices: str | int) -> dict[Symbol, Decimal]:
    return {Symbol(s): d(p) for s, p in prices.items()}


def test_fills_at_the_opening_prices_with_weights_of_the_value_at_the_open() -> None:
    # Held 100 AAPL, worth 20,000 at the open of 200; value 100,050 with 80,050 cash.
    result = execute_at_open(
        state(80_050, AAPL=100),
        opens(AAPL=200, MSFT=400),
        AS_OF,
        [target(AAPL, "0.1"), target(MSFT, "0.1")],
        RULES,
    )
    assert traded(result) == [
        ("AAPL", Side.SELL, d(50), d(10_000), d(5)),
        ("MSFT", Side.BUY, d(25), d(10_000), d(5)),
    ]
    assert all(f.price == f.notional.amount / f.order.quantity for f in result.fills)
    assert result.portfolio == state(80_040, AAPL=50, MSFT=25)
    assert result.rejections == ()


def test_an_open_fill_matches_a_snapshot_fill_at_the_same_prices() -> None:
    portfolio = state(50_000, KO=100, MSFT=40)
    prices = {Symbol("AAPL"): d("187.43"), Symbol("KO"): d("61.5"), Symbol("MSFT"): d("415.2")}
    targets = [target(AAPL, "0.2"), target(KO, "0"), target(MSFT, "0.15")]
    at_open = execute_at_open(portfolio, prices, AS_OF, targets, RULES)
    assert at_open == execute(portfolio, PriceSnapshot(AS_OF, prices), targets, RULES)


def test_an_order_for_a_symbol_with_no_opening_price_is_rejected_and_the_rest_fill() -> None:
    result = execute_at_open(
        state(10_000),
        opens(AAPL=100, MSFT=100),
        AS_OF,
        [target(IBM, "0.1"), target(MSFT, "0.1")],
        RULES,
    )
    assert reasons(result) == [("IBM", RejectReason.NO_OPENING_PRICE)]
    assert result.rejections[0].detail == "IBM has no opening price in the tick's fill prices"
    assert sides(result) == [("MSFT", Side.BUY)]


def test_a_holding_with_no_opening_price_rejects_every_target() -> None:
    held = state(10_000, IBM=5)
    result = execute_at_open(
        held, opens(AAPL=100), AS_OF, [target(AAPL, "0.1"), target(IBM, "0")], RULES
    )
    assert reasons(result) == [
        ("AAPL", RejectReason.UNPRICED_HOLDING),
        ("IBM", RejectReason.UNPRICED_HOLDING),
    ]
    assert (
        result.rejections[0].detail == "no opening price for holdings IBM, so no value at the open"
    )
    assert result.fills == ()
    assert result.portfolio is held
