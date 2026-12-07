"""Picker kinds only the runner tests register: each misbehaves in one way."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from stockpicker.core.types import PriceSnapshot, TargetWeightOrder
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerError, PickerSetup, Research
from stockpicker.pickers.registry import register
from tests.stockpicker.runner.simulated import AAPL, Simulation

CALLS: list[tuple[str, int]] = []
"""Each `test-undecided` decision asked for: its run and tick."""


@register("test-undecided")
class Undecided:
    """Buys AAPL at its first tick, then cannot decide, keeping its notes."""

    def __init__(self, setup: PickerSetup):
        setup.picker.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        CALLS.append((briefing.run, briefing.tick))
        if briefing.tick == 1:
            return Decision((TargetWeightOrder(AAPL, Decimal("0.5"), "a hunch"),), "remember AAPL")
        raise PickerError(f"no answer; my notes said {notes!r}")


@register("test-sessions")
class WithSessions:
    """Reports model sessions: deciding at its first tick, failing at its second."""

    def __init__(self, setup: PickerSetup):
        setup.picker.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        if briefing.tick > 1:
            raise PickerError("limit", session={"outcome": "usage-limit", "attempts": 1})
        orders = (TargetWeightOrder(AAPL, Decimal("0.5"), "a hunch"),)
        return Decision(orders, "n", session={"outcome": "orders", "attempts": 2})


WEDGED: list[bool] = []
"""While it holds anything, `test-wedged` cannot be built."""


@register("test-wedged")
class Wedged:
    """Cannot be built while `WEDGED` holds anything; holds otherwise."""

    def __init__(self, setup: PickerSetup):
        if WEDGED:
            raise setup.picker.table().fail("kind", "wedged")

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        return Decision((), notes)


SLOW: list[Simulation] = []
"""The simulation whose clock `test-slow` moves on."""


@register("test-slow")
class Slow:
    """Takes past the decision window to decide: it moves `SLOW`'s fake clock on."""

    def __init__(self, setup: PickerSetup):
        setup.picker.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        SLOW[0].clock.current += 70 * timedelta(minutes=1)
        return Decision((), notes)
