from decimal import Decimal

import pytest

from stockpicker.broker.rules import Rules, rules_for
from stockpicker.core.config import Portfolio
from stockpicker.core.types import Money, parse_symbol

AAPL = parse_symbol("AAPL")


def portfolio(*, long_only: bool = True, fractional_shares: bool = True) -> Portfolio:
    return Portfolio(
        starting_cash=Money(Decimal(100_000)),
        trade_cost_bps=Decimal(5),
        max_position_weight=Decimal("0.2"),
        long_only=long_only,
        fractional_shares=fractional_shares,
    )


def test_rules_come_from_the_universe_and_portfolio_settings() -> None:
    rules = rules_for([AAPL], portfolio())
    assert rules == Rules(frozenset({AAPL}), Decimal(5), Decimal("0.2"), fractional_shares=True)
    assert rules.cost_rate == Decimal("0.0005")
    assert rules.quantity_step == Decimal("0.000001")
    assert rules_for([AAPL], portfolio(fractional_shares=False)).quantity_step == 1


def test_a_config_that_allows_shorting_is_refused() -> None:
    with pytest.raises(ValueError, match="long-only"):
        rules_for([AAPL], portfolio(long_only=False))


@pytest.mark.parametrize(
    ("cost", "cap", "message"),
    [
        ("-1", "0.2", "trade cost"),
        ("10000", "0.2", "trade cost"),
        ("NaN", "0.2", "trade cost"),
        ("5", "0", "position cap"),
        ("5", "1.5", "position cap"),
        ("5", "Infinity", "position cap"),
    ],
)
def test_bad_rules_are_refused(cost: str, cap: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Rules(frozenset({AAPL}), Decimal(cost), Decimal(cap), fractional_shares=True)
