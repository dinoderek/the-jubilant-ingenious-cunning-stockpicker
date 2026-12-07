"""The golden end-to-end run: a simulated experiment whose whole ledger is checked in.

The experiment is the simulated one (`tests.stockpicker.runner.simulated`) with
the Claude picker, played by the fake `claude`, and all three baselines. Its
runs tick `TICKS` times on the fake clock and fixture bars, at either cadence,
with research written by fake researcher sessions. Its ledger, every file in
order with each session's `duration_ms` zeroed, is the golden file for that
cadence.

Regenerating the golden files is a deliberate act, reviewed in their diff:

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
    INTERVAL,
    SESSION,
    Simulation,
    untimed,
    write_experiment,
)

GOLDEN = Path(__file__).resolve().parent / "golden"
CADENCES = {"session": SESSION, "five-minutes": INTERVAL}
TICKS = 7
BASELINES = """
[baselines.index]
kind = "buy-and-hold-index"

[baselines.equal-weight]
kind = "equal-weight"

[baselines.random]
kind = "random"
seed = 7
"""


def golden_path(cadence: str) -> Path:
    """The checked-in golden ledger for a cadence."""
    return GOLDEN / f"{cadence}.jsonl"


def simulate(experiments: Path, data: Path, cadence: str) -> Simulation:
    """The golden experiment, written under `experiments` and ticked `TICKS` times at the
    cadence on a ledger in `data`."""
    experiment = write_experiment(
        experiments, cadence=CADENCES[cadence], picker="claude", baselines=BASELINES
    )
    sim = Simulation(data, experiment)
    for _ in range(TICKS):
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
    """Writes each cadence's golden file from a fresh run with the fake `claude`."""
    GOLDEN.mkdir(exist_ok=True)
    for cadence in CADENCES:
        with tempfile.TemporaryDirectory() as scratch, pytest.MonkeyPatch.context() as patch:
            root = Path(scratch)
            install(root, patch, "ok")
            sim = simulate(root / "experiments", root / "data", cadence)
            golden_path(cadence).write_text(ledger_text(sim), encoding="utf-8")
        sys.stdout.write(f"wrote {golden_path(cadence)}\n")


if __name__ == "__main__":
    regenerate()
