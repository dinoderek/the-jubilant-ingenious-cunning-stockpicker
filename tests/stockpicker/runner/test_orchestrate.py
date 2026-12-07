"""`run_experiment`'s refusals, before it writes anything."""

from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.data.capture import Pacing
from stockpicker.runner.orchestrate import Request, Span, run_experiment
from stockpicker.runner.tick import RunnerError
from stockpicker.universe.definition import load_universe
from tests.stockpicker.data.fakes import FakeMarket, FakeOpens, FakeSource, FakeTime
from tests.stockpicker.runner.simulated import (
    HISTORIES,
    OPENS,
    START,
    TICKS,
    write_experiment,
    write_universe,
)


def request(
    tmp_path: Path, data_dir: Path, universe: str = "sim", span: Span | None = None
) -> Request:
    config = load_experiment(write_experiment(tmp_path / "experiments"))
    definition = load_universe(write_universe(tmp_path / "universes", name=universe))
    market = FakeMarket(FakeSource(HISTORIES), FakeOpens(OPENS))
    clock = FakeTime(TICKS[-1] + timedelta(days=1))
    return Request(
        DataDir(data_dir),
        config,
        definition,
        lambda calendar: market,
        Pacing(clock.now, clock.sleep),
        span,
    )


def test_an_experiment_is_run_only_on_its_own_universe(tmp_path: Path, data_dir: Path) -> None:
    with pytest.raises(RunnerError, match="runs on sim, not other"):
        run_experiment(request(tmp_path, data_dir, universe="other"))
    assert not any(data_dir.rglob("*.jsonl"))


def test_a_range_must_start_before_it_ends(tmp_path: Path, data_dir: Path) -> None:
    span = Span(START, START)
    with pytest.raises(RunnerError, match="start before it ends"):
        run_experiment(request(tmp_path, data_dir, span=span))
    assert not any(data_dir.rglob("*.jsonl"))
