import json
from datetime import UTC, datetime
from decimal import Decimal

from stockpicker.core.types import Symbol
from stockpicker.pickers.briefing import (
    Briefing,
    Constraints,
    LastFills,
    PastFill,
    Performance,
    Position,
)

AAPL, KO = Symbol("AAPL"), Symbol("KO")


def test_the_briefing_is_a_json_object_of_exact_decimal_text() -> None:
    briefing = Briefing(
        run="mvp.picker.1",
        tick=3,
        now=datetime(2026, 12, 2, 21, 15, tzinfo=UTC),
        prices_as_of=datetime(2026, 12, 2, 21, 20, tzinfo=UTC),
        next_tick=datetime(2026, 12, 3, 21, 15, tzinfo=UTC),
        currency="USD",
        cash=Decimal("100.5"),
        positions=(
            Position(AAPL, Decimal("2"), Decimal("110"), Decimal("220"), Decimal("0.686427")),
            Position(KO, Decimal("1"), None, None, None),
        ),
        last_fills=LastFills(2, (PastFill(AAPL, Decimal("-1"), Decimal("110"), Decimal("0.055")),)),
        performance=Performance(Decimal("100000"), None, None, None, Decimal("100100"), None),
        constraints=Constraints((AAPL, KO), True, False, Decimal("0.2"), Decimal("5")),
    )
    data = briefing.to_data()
    assert json.loads(json.dumps(data)) == data
    assert data == {
        "schema": 1,
        "run": "mvp.picker.1",
        "tick": 3,
        "now": "2026-12-02T21:15:00Z",
        "prices_as_of": "2026-12-02T21:20:00Z",
        "next_tick": "2026-12-03T21:15:00Z",
        "currency": "USD",
        "cash": "100.5",
        "positions": [
            {
                "symbol": "AAPL",
                "quantity": "2",
                "price": "110",
                "value": "220",
                "weight": "0.686427",
            },
            {"symbol": "KO", "quantity": "1", "price": None, "value": None, "weight": None},
        ],
        "last_fills": {
            "tick": 2,
            "fills": [{"symbol": "AAPL", "quantity": "-1", "price": "110", "cost": "0.055"}],
        },
        "performance": {
            "starting_value": "100000",
            "value": None,
            "return_since_start": None,
            "return_since_last_tick": None,
            "peak_value": "100100",
            "drawdown": None,
        },
        "constraints": {
            "universe": ["AAPL", "KO"],
            "long_only": True,
            "fractional_shares": False,
            "max_position_weight": "0.2",
            "trade_cost_bps": "5",
        },
    }


def test_no_last_fills_is_null() -> None:
    briefing = Briefing(
        "r",
        1,
        datetime(2026, 12, 2, 21, 15, tzinfo=UTC),
        datetime(2026, 12, 2, 21, 15, tzinfo=UTC),
        datetime(2026, 12, 3, 21, 15, tzinfo=UTC),
        "USD",
        Decimal(1),
        (),
        None,
        Performance(Decimal(1), Decimal(1), Decimal(0), None, Decimal(1), Decimal(0)),
        Constraints((AAPL,), True, True, Decimal(1), Decimal(0)),
    )
    assert briefing.to_data()["last_fills"] is None
    assert briefing.to_data()["positions"] == []
