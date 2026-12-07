"""Runs: their IDs, their creation, and which of them an experiment still ticks."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import CONTENT_ID, digest
from stockpicker.core.tomltable import ConfigError
from stockpicker.ledger.events import LedgerError, run_event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.runs import (
    active_runs,
    create_planned,
    create_runs,
    planned_runs,
    run_id,
)
from stockpicker.universe.definition import load_universe
from tests.stockpicker.runner.simulated import (
    PICKER,
    START,
    write_experiment,
    write_universe,
)

TWO = PICKER.replace("repeats = 1", "repeats = 2")


def edit(directory: Path, old: str, new: str) -> None:
    path = directory / "experiment.toml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_an_experiment_plans_each_repeat_of_each_configuration_then_each_baseline(
    tmp_path: Path,
) -> None:
    config = load_experiment(write_experiment(tmp_path / "e", pickers=TWO))
    universe = load_universe(write_universe(tmp_path / "u"))
    planned = planned_runs(config, universe, START, replay=False)
    assert [(p.picker.name, p.repeat) for p in planned] == [
        ("lean", 1),
        ("lean", 2),
        ("index", 1),
        ("random", 1),
    ]
    for plan in planned:
        match = CONTENT_ID.fullmatch(plan.run)
        assert match is not None
        assert match["name"] == f"{plan.picker.name}-r{plan.repeat}"
        assert (plan.start, plan.replay) == (START, False)
    assert len({p.run for p in planned}) == 4


def test_a_run_id_follows_its_configuration_universe_research_start_and_repeat(
    tmp_path: Path,
) -> None:
    config = load_experiment(write_experiment(tmp_path / "e"))
    universe = load_universe(write_universe(tmp_path / "u"))
    picker = config.pickers[0]
    base = run_id(picker, universe, START, 1)
    assert run_id(picker, universe, START, 1) == base
    other = load_universe(write_universe(tmp_path / "v", name="other"))
    research = replace(universe, research=replace(universe.research, feed_lookback=2))
    changed = {
        run_id(replace(picker, id="lean-00000000"), universe, START, 1),
        run_id(picker, other, START, 1),
        run_id(picker, research, START, 1),
        run_id(picker, universe, START + timedelta(days=1), 1),
        run_id(picker, universe, START, 2),
    }
    assert base not in changed
    assert len(changed) == 5
    # The name is not part of the content: a renamed configuration has its own ID anyway.
    assert run_id(replace(picker, name="other"), universe, START, 1).startswith("other-r1-")


def test_creating_runs_records_each_start_once(tmp_path: Path, data_dir: Path) -> None:
    config = load_experiment(write_experiment(tmp_path / "e", pickers=TWO))
    universe = load_universe(write_universe(tmp_path / "u"))
    data = DataDir(data_dir)
    created = create_runs(data, config, universe, START, replay=True)
    assert [new for _, new in created] == [True] * 4
    ledger = Ledger(data)
    second = created[1][0]
    start = ledger.events(second.run)[0]
    assert (start.tick, start.kind, start.at) == (0, "run", START)
    assert start.data == {
        "starting_cash": {"amount": "100000", "currency": "USD"},
        "experiment": "sim",
        "picker": config.pickers[0].id,
        "name": "lean",
        "kind": "claude",
        "baseline": False,
        "settings": {
            "model": "sonnet",
            "effort": "medium",
            "prompt": digest(b"Pick well.\n")[:8],
        },
        "portfolio": config.portfolio.to_data(),
        "universe": "sim",
        "research": universe.research.digest(),
        "repeat": 2,
        "replay": True,
    }
    baseline = ledger.events(created[3][0].run)[0].data
    assert (baseline["baseline"], baseline["settings"]) == (True, {"seed": 7})
    again = create_runs(data, config, universe, START, replay=True)
    assert [new for _, new in again] == [False] * 4
    with pytest.raises(ValueError, match="exists, and is not a live run"):
        create_runs(data, config, universe, START, replay=False)
    active = active_runs(ledger, config, universe)
    assert sorted(r.run for r in active) == sorted(r.run for r, _ in created)
    assert {(r.repeat, r.replay, r.start) for r in active if r.picker.name == "lean"} == {
        (1, True, START),
        (2, True, START),
    }


def test_a_bad_kind_or_setting_creates_no_run(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(tmp_path / "e")
    edit(experiment, "seed = 7", "seed = -7")
    universe = load_universe(write_universe(tmp_path / "u"))
    with pytest.raises(ConfigError, match=r"baselines\.random\.seed"):
        create_runs(DataDir(data_dir), load_experiment(experiment), universe, START, False)
    assert Ledger(DataDir(data_dir)).runs() == []


def test_runs_are_created_only_on_the_experiment_s_universe(tmp_path: Path, data_dir: Path) -> None:
    config = load_experiment(write_experiment(tmp_path / "e"))
    other = load_universe(write_universe(tmp_path / "u", name="other"))
    with pytest.raises(ValueError, match="runs on sim, not other"):
        create_runs(DataDir(data_dir), config, other, START, False)


def test_a_removed_or_edited_configuration_s_runs_are_no_longer_active(
    tmp_path: Path, data_dir: Path
) -> None:
    experiment = write_experiment(tmp_path / "e")
    universe = load_universe(write_universe(tmp_path / "u"))
    data = DataDir(data_dir)
    created = [
        r.run for r, _ in create_runs(data, load_experiment(experiment), universe, START, False)
    ]
    ledger = Ledger(data)
    edit(experiment, 'effort = "medium"', 'effort = "high"')
    edit(experiment, "seed = 7", "seed = 8")
    edited = load_experiment(experiment)
    # Only the index baseline is the same configuration.
    assert [r.run for r in active_runs(ledger, edited, universe)] == [created[1]]
    # Another research setting is another set of runs, too.
    research = replace(universe, research=replace(universe.research, feed_lookback=2))
    assert active_runs(ledger, load_experiment(experiment), research) == []


def test_a_run_event_without_a_repeat_number_is_a_ledger_error(
    tmp_path: Path, data_dir: Path
) -> None:
    config = load_experiment(write_experiment(tmp_path / "e"))
    universe = load_universe(write_universe(tmp_path / "u"))
    ledger = Ledger(DataDir(data_dir))
    picker = config.pickers[0]
    ledger.record(
        run_event(
            "odd",
            START,
            config.portfolio.starting_cash,
            picker=picker.id,
            universe="sim",
            research=universe.research.digest(),
            repeat=True,
        )
    )
    with pytest.raises(LedgerError, match="run odd: its run event has no repeat number"):
        active_runs(ledger, config, universe)


def test_lowering_repeats_stops_the_repeats_above_it(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(tmp_path / "e", pickers=TWO)
    universe = load_universe(write_universe(tmp_path / "u"))
    data = DataDir(data_dir)
    created = [r for r, _ in create_runs(data, load_experiment(experiment), universe, START, False)]
    edit(experiment, "repeats = 2", "repeats = 1")
    active = active_runs(Ledger(data), load_experiment(experiment), universe)
    lean = [r for r in created if r.picker.name == "lean"]
    assert sorted(r.run for r in active) == sorted(r.run for r in created if r not in lean[1:])
    assert all(r.repeat == 1 for r in active)


def test_planned_runs_are_created_alone_and_once(tmp_path: Path, data_dir: Path) -> None:
    config = load_experiment(write_experiment(tmp_path / "e", pickers=TWO))
    universe = load_universe(write_universe(tmp_path / "u"))
    data = DataDir(data_dir)
    planned = planned_runs(config, universe, START, replay=False)
    first = create_planned(data, config, universe, planned[:1])
    assert [(plan.run, new) for plan, new in first] == [(planned[0].run, True)]
    rest = create_planned(data, config, universe, planned)
    assert [new for _, new in rest] == [False, True, True, True]
    assert Ledger(data).runs() == sorted(plan.run for plan in planned)
