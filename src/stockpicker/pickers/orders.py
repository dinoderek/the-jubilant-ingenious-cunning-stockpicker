"""The order schema: target weights with a reason per symbol.

Model-backed pickers write `orders.json`; the ledger's `orders` event holds the
same list. The shape, and nothing else:

    {"orders": [{"symbol": "AAPL", "weight": 0.05, "reason": "…"}, …]}

`weight` is a JSON number or a decimal string: a fraction of the portfolio's
value before the tick's trades. `reason` is non-empty text. An empty list
holds every position. Only the shape is checked here; the broker rejects, with
a reason, any order that breaks a portfolio rule, such as an unknown symbol, a
negative weight or one over the position cap.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from stockpicker.core.types import Symbol, TargetWeightOrder, parse_symbol

_ORDER_KEYS = frozenset({"symbol", "weight", "reason"})


class OrdersError(Exception):
    """Orders that do not fit the schema; `problems` lists each, with where it is."""

    def __init__(self, problems: Sequence[str]):
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


def parse_orders(text: str) -> tuple[TargetWeightOrder, ...]:
    """The orders an `orders.json` text holds; raises OrdersError listing every problem."""
    try:
        data = json.loads(text, parse_float=Decimal, parse_int=Decimal)
    except json.JSONDecodeError as error:
        raise OrdersError([f"not valid JSON: {error.msg} at line {error.lineno}"]) from error
    if not isinstance(data, dict) or set(data) != {"orders"}:
        raise OrdersError(['expected an object with one key, "orders"'])
    return read_orders(data["orders"])


def read_orders(items: Any) -> tuple[TargetWeightOrder, ...]:
    """The orders a JSON list holds; raises OrdersError listing every problem."""
    if not isinstance(items, list):
        raise OrdersError(["orders: expected a list"])
    problems: list[str] = []
    orders: list[TargetWeightOrder] = []
    for index, item in enumerate(items):
        order = _order(item, f"orders[{index}]", problems)
        if order is not None:
            orders.append(order)
    if problems:
        raise OrdersError(problems)
    return tuple(orders)


def orders_data(orders: Sequence[TargetWeightOrder]) -> list[dict[str, str]]:
    """Orders as the JSON list `read_orders` reads, weights as decimal strings."""
    return [{"symbol": o.symbol, "weight": str(o.weight), "reason": o.reason} for o in orders]


def _order(item: Any, where: str, problems: list[str]) -> TargetWeightOrder | None:
    if not isinstance(item, dict):
        problems.append(f"{where}: expected an object with symbol, weight and reason")
        return None
    found = len(problems)
    if set(item) != _ORDER_KEYS:
        keys = ", ".join(sorted(item))
        problems.append(f"{where}: expected the keys reason, symbol, weight; got {keys}")
    symbol = _symbol(item.get("symbol"))
    if symbol is None:
        problems.append(f"{where}.symbol: expected a ticker symbol, got {_shown(item, 'symbol')}")
    weight = _weight(item.get("weight"))
    if weight is None:
        problems.append(f"{where}.weight: expected a finite number, got {_shown(item, 'weight')}")
    reason = item.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        problems.append(f"{where}.reason: expected non-empty text")
    if len(problems) > found or symbol is None or weight is None or not isinstance(reason, str):
        return None
    return TargetWeightOrder(symbol, weight, reason)


def _shown(item: dict[str, Any], key: str) -> str:
    """An order's value as a problem shows it: a number as written, else its repr."""
    value = item.get(key)
    return str(value) if isinstance(value, Decimal) else repr(value)


def _symbol(value: Any) -> Symbol | None:
    try:
        return parse_symbol(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _weight(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, Decimal | str | int | float):
        return None
    try:
        weight = Decimal(str(value)) if not isinstance(value, Decimal) else value
    except InvalidOperation:
        return None
    return weight if weight.is_finite() else None
