from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stockpicker.data.source import ActionKind, CorporateAction, RawBar

WHEN = datetime(2026, 12, 2, 21, tzinfo=UTC)


def test_a_valid_raw_bar() -> None:
    bar = RawBar(WHEN, Decimal(10), Decimal(11), Decimal(9), Decimal("10.5"), 0)
    assert bar.close == Decimal("10.5")


@pytest.mark.parametrize(
    ("prices", "volume", "message"),
    [
        (("10", "11", "9", "0"), 1, "prices must be positive"),
        (("10", "11", "9", "NaN"), 1, "prices must be positive"),
        (("10", "11", "10.5", "10.2"), 1, "must bracket"),
        (("10", "10.1", "9", "10.2"), 1, "must bracket"),
        (("10", "11", "9", "10"), -1, "volume cannot be negative"),
    ],
)
def test_an_invalid_raw_bar_is_refused(
    prices: tuple[str, str, str, str], volume: int, message: str
) -> None:
    opened, high, low, close = (Decimal(p) for p in prices)
    with pytest.raises(ValueError, match=message):
        RawBar(WHEN, opened, high, low, close, volume)


def test_a_raw_bar_needs_a_utc_event_time() -> None:
    one = Decimal(1)
    with pytest.raises(ValueError, match="event_time must be"):
        RawBar(WHEN.astimezone(timezone(timedelta(hours=-5))), one, one, one, one, 0)


@pytest.mark.parametrize("value", ["0", "-1", "Infinity"])
def test_an_action_needs_a_positive_value(value: str) -> None:
    with pytest.raises(ValueError, match="a split value must be positive"):
        CorporateAction(ActionKind.SPLIT, WHEN, Decimal(value))


def test_action_kinds_are_spelled_as_stored() -> None:
    assert [kind.value for kind in ActionKind] == ["split", "dividend"]
