"""`sp run create` against a simulated experiment."""

import io
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.run import run_command
from tests.stockpicker.cli.simulated_sp import SimulatedSp


@pytest.fixture
def sp(tmp_path: Path) -> SimulatedSp:
    return SimulatedSp(tmp_path)


def test_run_create_creates_each_run_once(sp: SimulatedSp) -> None:
    assert sp("run", "create") == (
        0,
        "sim.picker.1 (equal-weight): created, starting 2026-11-30T20:35:00Z\n"
        "sim.index (buy-and-hold-index): created, starting 2026-11-30T20:35:00Z\n"
        "sim.random (random): created, starting 2026-11-30T20:35:00Z\n",
    )
    assert sp("run", "create", "sim") == (
        0,
        "sim.picker.1 (equal-weight): already exists\n"
        "sim.index (buy-and-hold-index): already exists\n"
        "sim.random (random): already exists\n",
    )


def test_run_create_reports_an_unknown_experiment_or_kind(
    sp: SimulatedSp, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sp("run", "create", "nope") == (1, "")
    assert (
        capsys.readouterr().err
        == "sp run: no experiment 'nope' in " + str(sp.experiments) + "; have sim\n"
    )
    config = sp.experiments / "sim" / "experiment.toml"
    good = config.read_text(encoding="utf-8")
    config.write_text(good.replace("equal-weight", "no-such-kind"))
    assert sp("run", "create") == (1, "")
    assert "picker.kind: unknown picker kind 'no-such-kind'" in capsys.readouterr().err
    config.write_text(good)
    assert sp("run", "create")[0] == 0


def test_run_needs_an_action() -> None:
    with pytest.raises(SystemExit) as exited:
        main(["run"], (run_command(),), io.StringIO())
    assert exited.value.code == 2
