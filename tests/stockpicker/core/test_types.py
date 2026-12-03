import dataclasses
import datetime as dt
import typing
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from stockpicker.core import calendar, clock, config, datadir, index, types
from stockpicker.core.types import (
    Bar,
    Money,
    PortfolioState,
    PriceSnapshot,
    TargetWeightOrder,
    Tick,
    parse_symbol,
)

T0 = datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
AAPL = parse_symbol("AAPL")
MSFT = parse_symbol("MSFT")


def make_bar(
    event_time: datetime = T0,
    fetch_time: datetime = T0 + timedelta(minutes=1),
    prices: tuple[str, str, str, str] = ("10", "12", "9", "11"),
    volume: int = 100,
) -> Bar:
    o, h, low, c = (Decimal(p) for p in prices)
    return Bar(AAPL, event_time, fetch_time, o, h, low, c, volume)


@pytest.mark.parametrize("text", ["AAPL", "V", "BRK.B", "BF-B", "A1"])
def test_symbols_parse(text: str) -> None:
    assert parse_symbol(text) == text


@pytest.mark.parametrize("text", ["", "aapl", "1A", "TOOLONGX", "A B", "A.", "A..B"])
def test_bad_symbols_are_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="ticker symbol"):
        parse_symbol(text)


def test_money_adds_subtracts_and_scales() -> None:
    ten, four = Money(Decimal("10")), Money(Decimal("4"))
    assert ten + four == Money(Decimal("14"))
    assert ten - four == Money(Decimal("6"))
    assert ten.scaled(Decimal("0.5")) == Money(Decimal("5"))


def test_money_refuses_to_mix_currencies_or_bad_values() -> None:
    with pytest.raises(ValueError, match="mix USD and EUR"):
        Money(Decimal(1)) + Money(Decimal(1), "EUR")
    with pytest.raises(ValueError, match="three-letter"):
        Money(Decimal(1), "dollars")
    with pytest.raises(ValueError, match="finite"):
        Money(Decimal("NaN"))


def test_a_valid_bar_carries_event_and_fetch_times() -> None:
    bar = make_bar()
    assert (bar.event_time, bar.fetch_time) == (T0, T0 + timedelta(minutes=1))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"event_time": datetime(2026, 12, 3, 21, 15)}, "UTC"),
        ({"fetch_time": T0 - timedelta(seconds=1)}, "before its event time"),
        ({"prices": ("0", "12", "9", "11")}, "positive"),
        ({"prices": ("10", "12", "11", "11")}, "bracket"),
        ({"prices": ("10", "10.5", "9", "11")}, "bracket"),
        ({"volume": -1}, "negative"),
    ],
)
def test_bad_bars_are_rejected(changes: dict[str, typing.Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make_bar(**changes)


def test_snapshots_copy_their_prices_and_reject_bad_ones() -> None:
    prices = {AAPL: Decimal("10")}
    snapshot = PriceSnapshot(T0, prices)
    prices[AAPL] = Decimal("99")
    assert snapshot.prices[AAPL] == Decimal("10")
    with pytest.raises(ValueError, match="positive"):
        PriceSnapshot(T0, {AAPL: Decimal("-1")})
    with pytest.raises(ValueError, match="UTC"):
        PriceSnapshot(datetime(2026, 1, 1), {})


def test_portfolio_value_is_cash_plus_positions_at_the_snapshot() -> None:
    state = PortfolioState(Money(Decimal("100")), {AAPL: Decimal("2.5"), MSFT: Decimal("1")})
    snapshot = PriceSnapshot(T0, {AAPL: Decimal("10"), MSFT: Decimal("20")})
    assert state.value(snapshot) == Money(Decimal("145.0"))


def test_portfolio_value_needs_a_price_for_every_position() -> None:
    state = PortfolioState(Money(Decimal("100")), {AAPL: Decimal("1")})
    with pytest.raises(ValueError, match="no price for AAPL"):
        state.value(PriceSnapshot(T0, {}))


def test_portfolio_rejects_a_non_finite_quantity() -> None:
    with pytest.raises(ValueError, match="finite"):
        PortfolioState(Money(Decimal(1)), {AAPL: Decimal("Infinity")})


def test_orders_take_any_finite_weight_and_leave_constraints_to_the_broker() -> None:
    assert TargetWeightOrder(AAPL, Decimal("0.5"), "why").weight == Decimal("0.5")
    assert TargetWeightOrder(AAPL, Decimal("-1"), "short").weight == Decimal("-1")
    with pytest.raises(ValueError, match="finite"):
        TargetWeightOrder(AAPL, Decimal("NaN"), "bad")


def test_ticks_validate_sequence_and_times() -> None:
    later = T0 + timedelta(days=1)
    assert Tick(1, T0, later).next_due == later
    with pytest.raises(ValueError, match="start at 1"):
        Tick(0, T0, later)
    with pytest.raises(ValueError, match="after this one"):
        Tick(1, T0, T0)
    with pytest.raises(ValueError, match="UTC"):
        Tick(1, datetime(2026, 1, 1), later)


def _field_types(cls: type) -> list[tuple[str, typing.Any]]:
    hints = typing.get_type_hints(cls)
    return [(f.name, hints[f.name]) for f in dataclasses.fields(cls)]


def _mentions_calendar_date(hint: typing.Any) -> bool:
    if hint is dt.date:
        return True
    return any(_mentions_calendar_date(arg) for arg in typing.get_args(hint))


def _schema_classes() -> list[type]:
    found: list[type] = []
    for module in (types, clock, config, calendar, datadir, index):
        for value in vars(module).values():
            owned = isinstance(value, type) and value.__module__ == module.__name__
            if owned and dataclasses.is_dataclass(value):
                found.append(typing.cast(type, value))
    return found


def test_no_schema_field_is_a_calendar_date() -> None:
    classes = _schema_classes()
    assert {c.__name__ for c in classes} >= {
        "Bar",
        "Tick",
        "DueTick",
        "Session",
        "ExperimentConfig",
        "DataDir",
    }
    banned_names = {"date", "day", "trading_day", "session_date"}
    for cls in classes:
        for name, hint in _field_types(cls):
            assert name not in banned_names, f"{cls.__name__}.{name} is named like a date"
            assert not _mentions_calendar_date(hint), f"{cls.__name__}.{name} is a calendar date"
