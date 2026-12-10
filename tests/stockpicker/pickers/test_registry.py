"""Picker kinds register in one place; a kind defined here needs no edit to any other file."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.config import load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import PriceSnapshot, TargetWeightOrder
from stockpicker.ledger.replay import state_at
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerSetup, Research
from stockpicker.pickers.registry import build_picker, picker_kinds, register
from tests.stockpicker.runner.simulated import KO, NO_PICKERS, Simulation, write_experiment


@register("test-all-in-ko")
class AllInKo:
    """A picker kind that only this test module defines: KO at its `weight` setting."""

    def __init__(self, setup: PickerSetup):
        table = setup.picker.table()
        self.weight = table.number("weight")
        table.done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        return Decision((TargetWeightOrder(KO, self.weight, "a test"),), "all in")


def test_the_built_in_kinds_are_found_without_being_imported_here() -> None:
    assert {"buy-and-hold-index", "equal-weight", "random"} <= set(picker_kinds())


def test_a_kind_registered_in_a_test_module_runs_an_experiment(
    tmp_path: Path, data_dir: Path
) -> None:
    baselines = "".join(
        f'\n[baselines.{name}]\nkind = "test-all-in-ko"\nweight = {weight}\n'
        for name, weight in (("half", "0.5"), ("quarter", "0.25"))
    )
    experiment = write_experiment(tmp_path / "experiments", pickers=NO_PICKERS, baselines=baselines)
    sim = Simulation(tmp_path, data_dir, experiment)
    assert [run.split("-r1-")[0] for run in sim.runs] == ["half", "quarter"]
    assert [r.fills for r in sim.step()] == [1, 1]
    for run, weight in zip(sim.runs, ("0.5", "0.25"), strict=True):
        state = state_at(sim.ledger, run)
        value = state.value
        assert value is not None
        held = state.portfolio.positions[KO] * state.marks[KO]
        assert abs(held / value.amount - Decimal(weight)) < Decimal("0.01")


def test_an_unknown_kind_names_the_known_ones(tmp_path: Path) -> None:
    config = load_experiment(write_experiment(tmp_path))
    spec = replace(config.pickers[1], kind="nope")
    setup = PickerSetup("r", spec, config.portfolio, DataDir(tmp_path))
    with pytest.raises(ConfigError, match=r"baselines\.index\.kind: unknown picker kind"):
        build_picker(setup)
    with pytest.raises(
        ConfigError, match="known: buy-and-hold-index, claude, codex, equal-weight, random"
    ):
        build_picker(setup)


def test_a_kind_name_is_registered_once_and_well_formed() -> None:
    with pytest.raises(ValueError, match="registered twice"):
        register("equal-weight")(AllInKo)
    with pytest.raises(ValueError, match="lower-case letters"):
        register("Bad Kind")
