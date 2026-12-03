"""`sp run create` and `sp tick` against a simulated experiment, with a fake clock and source."""

import fcntl
import io
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.run import run_command
from stockpicker.cli.tick import render_results, tick_command
from stockpicker.core.types import Tick
from stockpicker.data.capture import Pacing
from stockpicker.runner.tick import TICK_LOCK, TickResult
from tests.stockpicker.data.fakes import FakeSource, FakeTime
from tests.stockpicker.runner.simulated import CLOSES, HISTORIES, KO, START, write_experiment


class Sp:
    """`sp` with its run and tick commands on a fake clock and fixture bars."""

    def __init__(self, root: Path):
        self.experiments = root / "experiments"
        self.clock = FakeTime(START)
        pacing = Pacing(self.clock.now, self.clock.sleep)
        source = FakeSource(HISTORIES)
        self.commands = (run_command(pacing), tick_command(lambda _: source, pacing))

    def __call__(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        where = [] if argv[:2] == ("tick", "show") else ["--experiments", str(self.experiments)]
        status = main([*argv, *where], self.commands, out)
        return status, out.getvalue()


@pytest.fixture
def sp(tmp_path: Path) -> Sp:
    write_experiment(tmp_path / "experiments")
    return Sp(tmp_path)


def test_run_create_creates_each_run_once(sp: Sp) -> None:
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
    sp: Sp, capsys: pytest.CaptureFixture[str]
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
    config.write_text(good.replace("equal-weight", "no-such-kind"))
    assert sp("tick") == (1, "")
    assert "unknown picker kind 'no-such-kind'" in capsys.readouterr().err


def test_tick_runs_what_is_due_and_then_nothing(sp: Sp) -> None:
    assert sp("tick") == (0, "no tick is due\n")
    sp("run", "create")
    sp.clock.current = CLOSES[3] + timedelta(minutes=16)
    status, text = sp("tick")
    assert status == 0
    assert text == (
        "sim.picker.1 tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
        "sim.index tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
        "sim.random tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
    )
    assert sp("tick") == (0, "no tick is due\n")
    status, text = sp("tick", "show", "sim.index", "1")
    assert status == 0
    assert "[briefing] briefing" in text


def test_tick_reports_a_busy_data_directory(
    sp: Sp, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (data_dir / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert sp("tick") == (1, "")
    assert capsys.readouterr().err == f"sp tick: another sp tick is running on {data_dir}\n"


def test_tick_reports_a_bad_experiments_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert Sp(tmp_path / "nowhere")("tick") == (1, "")
    assert "not a directory" in capsys.readouterr().err


def test_results_say_what_each_tick_did() -> None:
    tick = Tick(4, CLOSES[3] + timedelta(minutes=15), CLOSES[4] + timedelta(minutes=15))
    results = [
        TickResult("a", tick, skipped=True),
        TickResult("b", tick, fills=1, rejections=2, error="timed out", missing=(KO,)),
    ]
    assert render_results(results) == [
        "a tick 4 at 2026-11-30T21:15:00Z: skipped, its decision window had passed",
        "b tick 4 at 2026-11-30T21:15:00Z: 1 fill, 2 rejected",
        "  the picker could not decide, so the run held: timed out",
        "  missing from the capture: KO",
    ]


def test_run_needs_an_action() -> None:
    with pytest.raises(SystemExit) as exited:
        main(["run"], (run_command(),), io.StringIO())
    assert exited.value.code == 2
