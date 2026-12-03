from decimal import Decimal

import pytest

from stockpicker.core.types import Symbol, TargetWeightOrder
from stockpicker.pickers.weights import capped_weights, target_orders

A, B, C = Symbol("A"), Symbol("B"), Symbol("C")


def scores(**values: str) -> dict[Symbol, Decimal]:
    return {Symbol(s): Decimal(v) for s, v in values.items()}


def test_weights_follow_the_scores_and_come_to_one() -> None:
    assert capped_weights(scores(B="1", A="3"), Decimal(1)) == {
        A: Decimal("0.75"),
        B: Decimal("0.25"),
    }


def test_the_cap_passes_its_excess_on_until_none_is_over() -> None:
    # A's share is cut to 0.4; B's then share of the rest would be 0.48, so it is cut too.
    weights = capped_weights(scores(A="10", B="6", C="1"), Decimal("0.4"))
    assert weights == {A: Decimal("0.4"), B: Decimal("0.4"), C: Decimal("0.2")}


def test_when_everything_is_capped_the_weights_come_to_less_than_one() -> None:
    weights = capped_weights(scores(A="1", B="1"), Decimal("0.3"))
    assert weights == {A: Decimal("0.3"), B: Decimal("0.3")}


def test_rounding_is_down_so_neither_the_cap_nor_one_is_exceeded() -> None:
    weights = capped_weights(scores(A="1", B="1", C="1"), Decimal(1))
    assert weights == dict.fromkeys((A, B, C), Decimal("0.333333"))
    assert sum(weights.values()) <= 1


def test_zero_negative_and_vanishing_scores_get_no_weight() -> None:
    weights = capped_weights(scores(A="1", B="0", C="-1"), Decimal(1))
    assert weights == {A: Decimal(1)}
    assert capped_weights(scores(A="1", B="0.0000000001"), Decimal(1)) == {A: Decimal("0.999999")}
    assert capped_weights({}, Decimal(1)) == {}


@pytest.mark.parametrize("cap", ["0", "1.1"])
def test_the_cap_must_be_a_fraction(cap: str) -> None:
    with pytest.raises(ValueError, match="the cap must be above 0"):
        capped_weights(scores(A="1"), Decimal(cap))


def test_target_orders_are_in_symbol_order() -> None:
    orders = target_orders({B: Decimal("0.2"), A: Decimal("0.1")}, "why")
    assert orders == (
        TargetWeightOrder(A, Decimal("0.1"), "why"),
        TargetWeightOrder(B, Decimal("0.2"), "why"),
    )
