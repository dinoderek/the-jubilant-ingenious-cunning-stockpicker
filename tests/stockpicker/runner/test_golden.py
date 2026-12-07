"""End to end: the simulated experiment reproduces its golden ledger at either cadence."""

from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.ledger.events import FILL, SNAPSHOT
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.runner.golden import CADENCES, TICKS, golden_path, ledger_text, simulate

SUBJECTS = sorted(["market", "AAPL", "MSFT", "KO"])


@pytest.mark.parametrize("cadence", list(CADENCES))
def test_the_simulated_run_reproduces_its_golden_ledger(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, cadence: str
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path / "experiments", data_dir, cadence)
    golden = golden_path(cadence).read_text(encoding="utf-8")
    regenerate = "if the change is meant, run: uv run python -m tests.stockpicker.runner.golden"
    assert ledger_text(sim) == golden, regenerate
    # The Claude picker ran one session a tick; the baselines called no model.
    assert fake.behaviours() == ["ok"] * TICKS
    # The first tick researched every subject; the session cadence's last, a week on, again.
    rounds = 2 if cadence == "session" else 1
    assert [subject for subject, _ in fake.researched()] == sorted(SUBJECTS * rounds)


@pytest.mark.parametrize("cadence", list(CADENCES))
def test_each_tick_fills_at_the_snapshot_prices_the_picker_saw(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, cadence: str
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path / "experiments", data_dir, cadence)
    seen = [{s: Decimal(p) for s, p in call["prices"].items()} for call in fake.calls()]
    assert len(seen) == TICKS
    filled = 0
    for run in sim.runs:
        for tick in range(1, TICKS + 1):
            events = sim.events(run, tick)
            (snapshot,) = [e.data["prices"] for e in events if e.kind == SNAPSHOT]
            prices = {s: Decimal(p) for s, p in snapshot.items()}
            fills = [e.data for e in events if e.kind == FILL]
            assert all(Decimal(fill["price"]) == prices[fill["symbol"]] for fill in fills)
            filled += len(fills)
            if run == "sim.picker.1":
                assert seen[tick - 1] == prices
    assert filled > len(sim.runs) * 3
