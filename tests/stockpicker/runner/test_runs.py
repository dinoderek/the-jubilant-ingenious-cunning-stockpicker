from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.core.tomltable import ConfigError
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.store import Ledger
from stockpicker.runner.runs import active_runs, create_runs, planned_runs
from tests.stockpicker.runner.simulated import START, write_experiment


def test_runs_are_named_by_experiment_and_spec(tmp_path: Path) -> None:
    experiment = write_experiment(tmp_path)
    text = (experiment / "experiment.toml").read_text(encoding="utf-8")
    (experiment / "experiment.toml").write_text(text.replace("runs = 1", "runs = 2"))
    planned = planned_runs(load_experiment(experiment))
    assert [(p.run, p.spec.kind) for p in planned] == [
        ("sim.picker.1", "equal-weight"),
        ("sim.picker.2", "equal-weight"),
        ("sim.index", "buy-and-hold-index"),
        ("sim.random", "random"),
    ]


def test_a_run_id_the_ledger_cannot_hold_is_refused(tmp_path: Path) -> None:
    config = load_experiment(write_experiment(tmp_path, name="x" * 60))
    with pytest.raises(LedgerError, match="not a run ID"):
        planned_runs(config)


def test_creating_runs_records_each_start_once(tmp_path: Path, data_dir: Path) -> None:
    config = load_experiment(write_experiment(tmp_path))
    data = DataDir(data_dir)
    created = create_runs(data, config, START)
    assert [(p.run, new) for p, new in created] == [
        ("sim.picker.1", True),
        ("sim.index", True),
        ("sim.random", True),
    ]
    ledger = Ledger(data)
    start = ledger.events("sim.random")[0]
    assert (start.tick, start.kind, start.at) == (0, "run", START)
    assert start.data == {
        "starting_cash": {"amount": "100000", "currency": "USD"},
        "experiment": "sim",
        "fingerprint": config.fingerprint,
        "kind": "random",
        "baseline": True,
    }
    assert ledger.events("sim.picker.1")[0].data["baseline"] is False
    later = create_runs(data, config, START + timedelta(days=1))
    assert [new for _, new in later] == [False, False, False]
    assert format_instant(ledger.events("sim.index")[0].at) == format_instant(START)
    assert [p.run for p in active_runs(ledger, config)] == [
        "sim.picker.1",
        "sim.index",
        "sim.random",
    ]


def test_a_bad_kind_or_setting_creates_no_run(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(tmp_path)
    text = (experiment / "experiment.toml").read_text(encoding="utf-8")
    (experiment / "experiment.toml").write_text(text.replace("seed = 7", "seed = -7"))
    with pytest.raises(ConfigError, match=r"baselines\.random\.seed"):
        create_runs(DataDir(data_dir), load_experiment(experiment), START)
    assert Ledger(DataDir(data_dir)).runs() == []
