"""Each baseline's orders for a given briefing."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.config import PickerConfig, load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import PriceSnapshot, Symbol
from stockpicker.pickers.briefing import (
    Briefing,
    Constraints,
    LastFills,
    PastFill,
    Performance,
    Position,
)
from stockpicker.pickers.interface import Picker, PickerSetup, Research
from stockpicker.pickers.registry import build_picker

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 1, 21, 15, tzinfo=UTC)
AAPL, MSFT, KO, GS = Symbol("AAPL"), Symbol("MSFT"), Symbol("KO"), Symbol("GS")
UNIVERSE = (AAPL, MSFT, KO, GS)
PRICES = PriceSnapshot(
    NOW, {AAPL: Decimal("200"), MSFT: Decimal("400"), KO: Decimal("60"), GS: Decimal("900")}
)


def briefing(tick: int = 1, cap: str = "0.5", **changes: Any) -> Briefing:
    plain = Briefing(
        run="r",
        tick=tick,
        now=NOW,
        prices_as_of=NOW,
        next_tick=NOW + timedelta(days=1),
        currency="USD",
        cash=Decimal("100000"),
        positions=(),
        last_fills=None,
        performance=Performance(Decimal("100000"), Decimal("100000"), *(None,) * 4),
        constraints=Constraints(UNIVERSE, True, True, Decimal(cap), Decimal("5")),
    )
    return replace(plain, **changes)


def picker(kind: str, tmp_path: Path, **settings: Any) -> Picker:
    config = load_experiment(REPO / "experiments" / "mvp")
    spec = PickerConfig(
        "b", kind, True, 1, None, "", settings, "b-00000000", Path("exp.toml"), "baselines.b"
    )
    return build_picker(PickerSetup("r", spec, config.portfolio, DataDir(tmp_path)))


def weights(picked: Picker, given: Briefing, prices: PriceSnapshot = PRICES) -> dict[str, str]:
    decision = picked.decide(given, prices, "", Research())
    return {o.symbol: str(o.weight) for o in decision.orders}


def test_equal_weight_rebalances_the_priced_universe_every_tick(tmp_path: Path) -> None:
    equal = picker("equal-weight", tmp_path)
    for tick in (1, 2, 9):
        assert weights(equal, briefing(tick)) == dict.fromkeys(("AAPL", "GS", "KO", "MSFT"), "0.25")
    unpriced_ko = PriceSnapshot(NOW, {s: p for s, p in PRICES.prices.items() if s != KO})
    assert weights(equal, briefing(), unpriced_ko) == dict.fromkeys(
        ("AAPL", "GS", "MSFT"), "0.333333"
    )
    decision = equal.decide(briefing(), PRICES, "old notes", Research())
    assert decision.notes == "Equal weights across 4 symbols."
    assert {o.reason for o in decision.orders} == {"equal weight"}


def test_equal_weight_stays_under_the_position_cap(tmp_path: Path) -> None:
    assert weights(picker("equal-weight", tmp_path), briefing(cap="0.2")) == dict.fromkeys(
        ("AAPL", "GS", "KO", "MSFT"), "0.2"
    )


def test_buy_and_hold_index_buys_at_price_weights_under_the_cap(tmp_path: Path) -> None:
    index = picker("buy-and-hold-index", tmp_path)
    # Prices come to 1560; GS's 900 would be 0.577, so the cap cuts it and the rest share 0.6.
    assert weights(index, briefing(cap="0.4")) == {
        "AAPL": "0.181818",
        "GS": "0.4",
        "KO": "0.054545",
        "MSFT": "0.363636",
    }
    uncapped = weights(index, briefing(cap="1"))
    assert uncapped == {"AAPL": "0.128205", "GS": "0.576923", "KO": "0.038461", "MSFT": "0.25641"}


def test_buy_and_hold_index_trades_only_at_its_first_tick(tmp_path: Path) -> None:
    index = picker("buy-and-hold-index", tmp_path)
    assert weights(index, briefing(1))
    held = Position(AAPL, Decimal(1), Decimal(200), Decimal(200), Decimal("0.01"))
    filled = LastFills(1, (PastFill(AAPL, Decimal(1), Decimal(200), Decimal("0.1")),))
    later = index.decide(
        briefing(2, positions=(held,), last_fills=filled), PRICES, "kept", Research()
    )
    assert later.orders == ()
    assert later.notes == "kept"
    # Even after selling out by some other means, it does not buy again.
    assert weights(index, briefing(3, last_fills=filled)) == {}


def test_the_random_picker_repeats_for_one_seed_and_differs_for_another(tmp_path: Path) -> None:
    one, same, other = (picker("random", tmp_path, seed=s) for s in (7, 7, 8))
    first = weights(one, briefing(1))
    assert weights(same, briefing(1)) == first
    assert weights(other, briefing(1)) != first
    assert weights(one, briefing(2)) != first
    assert set(first) == {"AAPL", "GS", "KO", "MSFT"}
    total = sum(Decimal(w) for w in first.values())
    assert Decimal("0.99999") < total <= 1
    assert all(Decimal(w) <= Decimal("0.5") for w in first.values())
    assert {o.reason for o in one.decide(briefing(), PRICES, "", Research()).orders} == {
        "random weight, seed 7"
    }


@pytest.mark.parametrize(
    ("kind", "settings", "message"),
    [
        ("random", {}, "baselines.b.seed: missing"),
        ("random", {"seed": -1}, "baselines.b.seed: expected a whole number"),
        ("random", {"seed": 1, "extra": 2}, "baselines.b.extra: unknown key"),
        ("equal-weight", {"seed": 1}, "baselines.b.seed: unknown key"),
        ("buy-and-hold-index", {"x": 1}, "baselines.b.x: unknown key"),
    ],
)
def test_baseline_settings_are_strict(
    tmp_path: Path, kind: str, settings: dict[str, Any], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        picker(kind, tmp_path, **settings)
