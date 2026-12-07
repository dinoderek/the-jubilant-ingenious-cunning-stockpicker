"""The golden end-to-end run: a simulated experiment whose whole ledger is checked in.

The experiment is the simulated one (`tests.stockpicker.runner.simulated`): a Claude
picker configuration with two repeats, played by the fake `claude`, and all three
baselines. Its runs tick live at every fixture tick, deciding on the package the
collector saved at the cutoff and filling at the next open, with research written by
fake research sessions. Its ledger, every file in order with each session's
`duration_ms` zeroed, is the golden file.

Regenerating the golden file is a deliberate act, reviewed in its diff:

    uv run python -m tests.stockpicker.runner.golden
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

from stockpicker.core.records import encode_json
from stockpicker.ledger.events import Event
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.runner.simulated import (
    PICKER,
    TICKS,
    Simulation,
    untimed,
    write_experiment,
)

GOLDEN = Path(__file__).resolve().parent / "golden" / "ledger.jsonl"
REPEATS = 2
BASELINES = """
[baselines.index]
kind = "buy-and-hold-index"

[baselines.equal-weight]
kind = "equal-weight"

[baselines.random]
kind = "random"
seed = 7
"""


def simulate(root: Path, data: Path) -> Simulation:
    """The golden experiment, written under `root` and ticked live at every fixture tick
    on a ledger in `data`."""
    pickers = PICKER.replace("repeats = 1", f"repeats = {REPEATS}")
    experiment = write_experiment(root / "experiments", pickers=pickers, baselines=BASELINES)
    sim = Simulation(root, data, experiment)
    for _ in TICKS:
        sim.step()
    return sim


def ledger_text(sim: Simulation) -> str:
    """The simulation's ledger files, concatenated in order, untimed."""
    records = [
        json.loads(line)
        for body in sim.ledger_bytes().values()
        for line in body.decode("utf-8").splitlines()
    ]
    events = untimed([Event.from_record(record) for record in records])
    return "".join(encode_json(event.to_record()) + "\n" for event in events)


def regenerate() -> None:
    """Writes the golden file from a fresh run with the fake `claude`."""
    GOLDEN.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch, pytest.MonkeyPatch.context() as patch:
        root = Path(scratch)
        install(root, patch, "ok")
        sim = simulate(root, root / "data")
        GOLDEN.write_text(ledger_text(sim), encoding="utf-8")
    sys.stdout.write(f"wrote {GOLDEN}\n")


if __name__ == "__main__":
    regenerate()
