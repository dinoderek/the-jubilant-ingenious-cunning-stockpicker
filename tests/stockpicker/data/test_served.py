from datetime import UTC, datetime
from decimal import Decimal

import pytest

from stockpicker.core.timeutil import format_instant
from stockpicker.data.served import ServedError, keyed, price_of, symbols_of

INSTANT = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)


def test_the_key_accepts_only_the_universe_and_instant() -> None:
    match = keyed("small", INSTANT)
    stamp = format_instant(INSTANT)
    assert match({"universe": "small", "instant": stamp})
    assert not match({"universe": "large", "instant": stamp})
    assert not match({"universe": "small", "instant": "2026-12-01T13:31:00Z"})
    assert not match({})


def test_symbols_are_read_back_as_symbols() -> None:
    assert symbols_of(["AAPL", "BRK-B"], "x") == ("AAPL", "BRK-B")
    with pytest.raises(ServedError, match="x: expected a list"):
        symbols_of("AAPL", "x")
    with pytest.raises(ServedError, match="x: not a ticker symbol"):
        symbols_of(["aapl"], "x")


def test_a_price_is_a_positive_number() -> None:
    assert price_of("101.5", "x") == Decimal("101.5")
    for bad in ("abc", "0", "-1", "NaN", None):
        with pytest.raises(ServedError, match="x:"):
            price_of(bad, "x")
