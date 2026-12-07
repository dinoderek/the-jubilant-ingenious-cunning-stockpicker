"""The capture before a cutoff: what it covers, and when it has nothing to do."""

from datetime import timedelta
from pathlib import Path

from stockpicker.data.capture import Pacing
from stockpicker.runner.precapture import capture_before_cutoff
from stockpicker.universe.definition import load_universe
from tests.stockpicker.data.fakes import FakeTime
from tests.stockpicker.runner.simulated import (
    AAPL,
    KO,
    MSFT,
    TICKS,
    Simulation,
    write_universe,
)


def test_a_held_symbol_that_left_the_universe_is_captured_with_the_members(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    sim.decide(TICKS[0])  # its package prices KO, then a member
    members = {"AAPL": "", "MSFT": "", "KO": "2026-12-01T20:00:00Z"}
    gone = load_universe(write_universe(tmp_path / "gone", members=members))
    clock = FakeTime(TICKS[1] - timedelta(minutes=30))
    report = capture_before_cutoff(sim.data, gone, lambda cal: sim.market, Pacing(clock.now))
    assert report is not None
    assert report.symbols == (AAPL, KO, MSFT)
    assert gone.membership.members_at(clock.now()) == (AAPL, MSFT)


def test_nothing_is_captured_once_every_symbol_is_stored_or_answered_for(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    universe = sim.universe
    clock = FakeTime(TICKS[0] - timedelta(minutes=30))
    pacing = Pacing(clock.now)
    first = capture_before_cutoff(sim.data, universe, lambda cal: sim.market, pacing)
    assert first is not None
    calls = len(sim.market.bars.calls)
    clock.current += timedelta(minutes=5)
    assert capture_before_cutoff(sim.data, universe, lambda cal: sim.market, pacing) is None
    assert len(sim.market.bars.calls) == calls


def test_a_symbol_the_source_answered_without_the_bar_is_not_captured_again(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    halted = sim.market.bars.histories[KO]
    sim.market.bars.histories[KO] = type(halted)(halted.bars[:3], halted.actions)
    clock = FakeTime(TICKS[0] - timedelta(minutes=30))
    pacing = Pacing(clock.now)
    first = capture_before_cutoff(sim.data, sim.universe, lambda cal: sim.market, pacing)
    assert first is not None
    assert first.missing == (KO,)
    calls = len(sim.market.bars.calls)
    clock.current += timedelta(minutes=5)
    assert capture_before_cutoff(sim.data, sim.universe, lambda cal: sim.market, pacing) is None
    assert len(sim.market.bars.calls) == calls


def test_a_symbol_the_source_did_not_answer_for_is_captured_again(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    clock = FakeTime(TICKS[0] - timedelta(minutes=30))
    pacing = Pacing(clock.now)
    sim.market.bars.drops = [{KO}]
    first = capture_before_cutoff(sim.data, sim.universe, lambda cal: sim.market, pacing)
    assert first is not None
    assert first.answered == (AAPL, MSFT)
    clock.current += timedelta(minutes=5)
    second = capture_before_cutoff(sim.data, sim.universe, lambda cal: sim.market, pacing)
    assert second is not None
    assert second.missing == ()
