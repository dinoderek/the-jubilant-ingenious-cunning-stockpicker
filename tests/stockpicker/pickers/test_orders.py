from decimal import Decimal

import pytest

from stockpicker.core.types import Symbol, TargetWeightOrder
from stockpicker.pickers.orders import OrdersError, orders_data, parse_orders, read_orders

AAPL, KO = Symbol("AAPL"), Symbol("KO")


def test_orders_json_is_read_exactly() -> None:
    text = """{"orders": [
        {"symbol": "AAPL", "weight": 0.1, "reason": "growth"},
        {"symbol": "KO", "weight": "0.05", "reason": "dividends"},
        {"symbol": "MSFT", "weight": 0, "reason": "sell it all"}
    ]}"""
    assert parse_orders(text) == (
        TargetWeightOrder(AAPL, Decimal("0.1"), "growth"),
        TargetWeightOrder(KO, Decimal("0.05"), "dividends"),
        TargetWeightOrder(Symbol("MSFT"), Decimal(0), "sell it all"),
    )
    assert parse_orders('{"orders": []}') == ()


def test_orders_round_trip_through_their_recorded_form() -> None:
    orders = (TargetWeightOrder(AAPL, Decimal("0.125"), "why"),)
    assert orders_data(orders) == [{"symbol": "AAPL", "weight": "0.125", "reason": "why"}]
    assert read_orders(orders_data(orders)) == orders


@pytest.mark.parametrize(
    ("text", "problems"),
    [
        ("{", ["not valid JSON: Expecting property name enclosed in double quotes at line 1"]),
        ("[]", ['expected an object with one key, "orders"']),
        ('{"orders": [], "notes": "x"}', ['expected an object with one key, "orders"']),
        ('{"orders": {}}', ["orders: expected a list"]),
        ('{"orders": [1]}', ["orders[0]: expected an object with symbol, weight and reason"]),
        (
            '{"orders": [{"symbol": "aapl", "weight": "x", "reason": " "}]}',
            [
                "orders[0].symbol: expected a ticker symbol, got 'aapl'",
                "orders[0].weight: expected a finite number, got 'x'",
                "orders[0].reason: expected non-empty text",
            ],
        ),
        (
            '{"orders": [{"symbol": "KO", "weight": true, "reason": 3}]}',
            [
                "orders[0].weight: expected a finite number, got True",
                "orders[0].reason: expected non-empty text",
            ],
        ),
        (
            '{"orders": [{"symbol": "KO", "weight": "NaN", "reason": "r", "size": 1}]}',
            [
                "orders[0]: expected the keys reason, symbol, weight; got reason, size, symbol,"
                " weight",
                "orders[0].weight: expected a finite number, got 'NaN'",
            ],
        ),
        (
            '{"orders": [{"symbol": "KO", "weight": 1, "reason": "ok"}, {"symbol": 5}]}',
            [
                "orders[1]: expected the keys reason, symbol, weight; got symbol",
                "orders[1].symbol: expected a ticker symbol, got 5",
                "orders[1].weight: expected a finite number, got None",
                "orders[1].reason: expected non-empty text",
            ],
        ),
    ],
)
def test_every_problem_is_listed_with_its_place(text: str, problems: list[str]) -> None:
    with pytest.raises(OrdersError) as raised:
        parse_orders(text)
    assert list(raised.value.problems) == problems
    assert str(raised.value) == "; ".join(problems)


def test_a_float_weight_is_read_by_its_text() -> None:
    assert read_orders([{"symbol": "KO", "weight": 0.1, "reason": "r"}])[0].weight == Decimal("0.1")
