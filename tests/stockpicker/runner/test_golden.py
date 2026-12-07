"""End to end: the simulated experiment reproduces its golden ledger."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.ledger.events import FILL, SNAPSHOT
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.runner.golden import GOLDEN, REPEATS, ledger_text, simulate
from tests.stockpicker.runner.simulated import OPENS, TICKS

HOUR = timedelta(hours=1)


def test_the_simulated_run_reproduces_its_golden_ledger(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    regenerate = "if the change is meant, run: uv run python -m tests.stockpicker.runner.golden"
    assert ledger_text(sim) == GOLDEN.read_text(encoding="utf-8"), regenerate
    # Each repeat of the Claude picker ran one session a tick; the baselines called no model.
    assert fake.behaviours() == ["ok"] * REPEATS * len(TICKS)


def test_each_tick_values_at_the_last_closes_the_picker_saw_and_fills_at_the_open(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    seen = [{s: Decimal(p) for s, p in call["prices"].items()} for call in fake.calls()]
    assert len(seen) == REPEATS * len(TICKS)
    filled = 0
    for run in sim.runs:
        for tick, instant in enumerate(TICKS, start=1):
            events = sim.events(run, tick)
            (snapshot,) = [e.data["prices"] for e in events if e.kind == SNAPSHOT]
            prices = {s: Decimal(p) for s, p in snapshot.items()}
            if run.startswith("lean-"):
                assert prices in seen
            fills = [e.data for e in events if e.kind == FILL]
            opens = OPENS[instant + HOUR]
            assert all(Decimal(fill["price"]) == opens[fill["symbol"]] for fill in fills)
            filled += len(fills)
    assert filled > len(sim.runs) * 3
