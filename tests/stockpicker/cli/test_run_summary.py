"""`sp run`'s summary lines, from summaries built by hand."""

from datetime import timedelta
from typing import Any

import pytest

from stockpicker.cli.common import CommandError
from stockpicker.cli.run import _span, render_summary
from stockpicker.core.types import Tick
from stockpicker.runner.orchestrate import Span, Summary
from stockpicker.runner.tick import Outcome, TickResult
from tests.stockpicker.runner.simulated import HOUR, TICKS

CUTOFF = TICKS[0]
OPEN = CUTOFF + HOUR
AFTER_CUTOFF = CUTOFF + timedelta(minutes=1)
AFTER_OPEN = OPEN + timedelta(minutes=16)


def _result(run: str, outcome: Outcome, **fields: Any) -> TickResult:
    tick = Tick(1, CUTOFF, CUTOFF + timedelta(days=1))
    return TickResult(run, tick, outcome, **fields)


def _summary(**fields: Any) -> Summary:
    base: dict[str, Any] = {
        "experiment": "sim",
        "at": AFTER_CUTOFF,
        "span": None,
        "runs": 3,
        "started": 0,
        "captured": None,
        "collected": (),
        "reused": 0,
        "ticks": (),
        "problems": (),
    }
    return Summary(**{**base, **fields})


def test_a_summary_with_nothing_in_it_says_so() -> None:
    assert render_summary(_summary()) == [
        "experiment sim, live, as of 2026-12-01T13:31:00Z",
        "runs: 3, 0 new",
        "nothing to do",
    ]


def test_a_summary_counts_each_state_a_tick_is_in() -> None:
    open_ = OPEN
    ticks = (
        _result("a", Outcome.FILLED, fills=2, rejections=1),
        _result("b", Outcome.FILLED, fills=0, error="the picker timed out"),
        _result("c", Outcome.UNFILLED, session_open=open_),
        _result("d", Outcome.SKIPPED),
        _result("e", Outcome.NO_PACKAGE),
    )
    summary = _summary(runs=5, ticks=ticks, span=Span(CUTOFF, AFTER_OPEN))
    assert render_summary(summary) == [
        "experiment sim, replay from 2026-12-01T13:30:00Z to 2026-12-01T14:46:00Z",
        "runs: 5, 0 new",
        "tick 2026-12-01T13:30:00Z: 5 runs, 2 filled, 1 decided, not yet filled,"
        " 1 skipped, past the decision window, 1 waiting for a package,"
        " fills at the open, 2026-12-01T14:30:00Z, 1 held after a picker error,"
        " 2 fills, 1 rejected orders",
    ]


def test_a_summary_lists_the_packages_it_saved() -> None:
    summary = _summary(collected=((CUTOFF, "sim-1a2b3c4d"),), reused=3)
    assert render_summary(summary)[2:] == [
        "packages: 1 collected, 3 reused",
        "  2026-12-01T13:30:00Z sim-1a2b3c4d",
    ]


def test_a_range_is_both_ends_or_neither() -> None:
    assert _span(None, None) is None
    assert _span(CUTOFF, AFTER_OPEN) == Span(CUTOFF, AFTER_OPEN)
    for start, end in ((CUTOFF, None), (None, AFTER_OPEN)):
        with pytest.raises(CommandError, match="go together"):
            _span(start, end)
