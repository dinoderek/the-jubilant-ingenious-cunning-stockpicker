"""Picker kinds register in one place; a kind defined here needs no edit to any other file."""

from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.config import RunSpec, load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import PriceSnapshot, TargetWeightOrder
from stockpicker.ledger.replay import state_at
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerSetup, Research
from stockpicker.pickers.registry import build_picker, picker_kinds, register
from tests.stockpicker.runner.simulated import KO, NO_BASELINES, Simulation, write_experiment


@register("test-all-in-ko")
class AllInKo:
    """A picker kind that only this test module defines: KO at its `weight` setting."""

    def __init__(self, setup: PickerSetup):
        table = setup.spec.table()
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
    experiment = write_experiment(
        tmp_path,
        picker="test-all-in-ko",
        baselines=NO_BASELINES.replace("[baselines]", "[baselines.ko]\nkind = 'test-all-in-ko'"),
    )
    text = (experiment / "experiment.toml").read_text(encoding="utf-8")
    text = text.replace('kind = "test-all-in-ko"', 'kind = "test-all-in-ko"\nweight = 0.5')
    text = text.replace("kind = 'test-all-in-ko'", "kind = 'test-all-in-ko'\nweight = 0.25")
    (experiment / "experiment.toml").write_text(text, encoding="utf-8")
    sim = Simulation(data_dir, experiment)
    assert sim.runs == ["sim.picker.1", "sim.ko"]
    assert [r.fills for r in sim.step()] == [1, 1]
    for run, weight in (("sim.picker.1", "0.5"), ("sim.ko", "0.25")):
        state = state_at(sim.ledger, run)
        value = state.value
        assert value is not None
        held = state.portfolio.positions[KO] * state.marks[KO]
        assert abs(held / value.amount - Decimal(weight)) < Decimal("0.001")


def test_an_unknown_kind_names_the_known_ones(tmp_path: Path) -> None:
    config = load_experiment(write_experiment(tmp_path))
    spec = RunSpec("x", "nope", 1, True, {}, Path("e.toml"), "baselines.x")
    with pytest.raises(ConfigError, match=r"e\.toml: baselines\.x\.kind: unknown picker kind"):
        build_picker(PickerSetup("r", config, spec, DataDir(tmp_path)))
    with pytest.raises(
        ConfigError, match="known: buy-and-hold-index, claude, equal-weight, random"
    ):
        build_picker(PickerSetup("r", config, spec, DataDir(tmp_path)))


def test_a_kind_name_is_registered_once_and_well_formed() -> None:
    with pytest.raises(ValueError, match="registered twice"):
        register("equal-weight")(AllInKo)
    with pytest.raises(ValueError, match="lower-case letters"):
        register("Bad Kind")
