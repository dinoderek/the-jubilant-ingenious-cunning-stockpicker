"""`sp tick show` against a scripted ledger, and `sp tick` against a simulated experiment,
both in the temporary data directory."""

import fcntl
import io
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.tick import render_results, render_tick
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Tick
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.tick import TICK_LOCK, Report, RunFailure, TickResult
from tests.stockpicker.cli.simulated_sp import SimulatedSp
from tests.stockpicker.ledger.scripted import AT, record_script
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.runner.simulated import CLOSES, KO, NO_BASELINES, write_experiment


@pytest.fixture
def scripted(data_dir: Path) -> Ledger:
    return record_script(Ledger(DataDir(data_dir)))


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


@pytest.mark.usefixtures("scripted")
def test_tick_show_prints_every_event_of_the_tick() -> None:
    # `briefing` is a kind the command has no special handling for.
    assert sp("tick", "show", "r1", "2") == (
        0,
        """\
run r1, tick 2, as of 2026-12-02T21:15:00Z: 4 events

[tick] tick
  next_due: 2026-12-03T21:15:00Z
  skipped: false

[snapshot] snapshot
  as_of: 2026-12-02T21:15:00Z
  prices:
    AAPL: 110
    MSFT: 190

[briefing] briefing
  cash: 79990
  note: |
    hold
    or not

[fill/AAPL] fill
  cost:
    amount: 2.2
    currency: USD
  price: 110
  quantity: -40
  symbol: AAPL
""",
    )


@pytest.mark.usefixtures("scripted")
def test_tick_show_of_the_run_start_and_a_lone_event() -> None:
    status, text = sp("tick", "show", "r2", "1")
    assert status == 0
    assert text.splitlines()[0] == "run r2, tick 1, as of 2026-12-01T21:15:00Z: 1 event"
    status, text = sp("tick", "show", "r1", "0")
    assert status == 0
    assert "  starting_cash:\n    amount: 100000\n    currency: USD\n" in text


@pytest.mark.usefixtures("scripted")
def test_tick_show_errors_are_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert sp("tick", "show", "r1", "9") == (1, "")
    assert capsys.readouterr().err == "sp tick: run r1 has no events at tick 9\n"
    assert sp("tick", "show", "nobody", "1") == (1, "")
    assert capsys.readouterr().err == "sp tick: no run 'nobody' in the ledger\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["tick", "show"],
        ["tick", "show", "r1", "-1"],
        ["tick", "show", "r1", str(2**63)],
        ["tick", "show", "r1", "x"],
    ],
)
def test_tick_usage_errors(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        sp(*argv)
    assert exited.value.code == 2


def test_render_tick_shows_any_json_shape() -> None:
    data = {"empty": {}, "none": [], "items": ["a", {"b": None}, ["c"]], "n": 1.5, "flag": True}
    events = [Event("r1", 3, "custom", "custom", AT[3], data), Event("r1", 3, "bare", "x", AT[3])]
    assert render_tick(events)[2:] == [
        "[custom] custom",
        "  empty: {}",
        "  flag: true",
        "  items:",
        "    - a",
        "    -",
        "      b: null",
        "    -",
        "      - c",
        "  n: 1.5",
        "  none: []",
        "",
        "[bare] x",
        "  (no data)",
    ]


@pytest.fixture
def simulated(tmp_path: Path) -> SimulatedSp:
    return SimulatedSp(tmp_path)


def test_tick_runs_what_is_due_and_then_nothing(simulated: SimulatedSp) -> None:
    assert simulated("tick") == (0, "no tick is due\n")
    simulated("run", "create")
    simulated.clock.current = CLOSES[3] + timedelta(minutes=16)
    status, text = simulated("tick")
    assert status == 0
    assert text == (
        "sim.picker.1 tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
        "sim.index tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
        "sim.random tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected\n"
    )
    assert simulated("tick") == (0, "no tick is due\n")
    status, text = simulated("tick", "show", "sim.index", "1")
    assert status == 0
    assert "[briefing] briefing" in text


def test_tick_show_shows_what_the_claude_session_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "crash,ok")
    simulated = SimulatedSp(tmp_path, experiment=False)
    write_experiment(simulated.experiments, picker="claude", baselines=NO_BASELINES)
    simulated("run", "create")
    simulated.clock.current = CLOSES[3] + timedelta(minutes=16)
    assert simulated("tick")[0] == 0
    status, text = simulated("tick", "show", "sim.picker.1", "1")
    assert status == 0
    shown = text.split("[session] session\n")[1].split("\n\n")[0]
    for line in (
        "  attempts: 2",
        "  outcome: orders",
        "      outcome: crash",
        "      outcome: ok",
        "      purpose: decide",
        "    cache_read: 900",
    ):
        assert f"{line}\n" in f"{shown}\n"
    assert "  duration_ms: " in shown
    assert shown.count("      transcript: sessions/") == 2


def test_tick_reports_a_busy_data_directory(
    simulated: SimulatedSp, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (data_dir / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert simulated("tick") == (1, "")
    assert capsys.readouterr().err == f"sp tick: another sp tick is running on {data_dir}\n"


def test_tick_reports_a_bad_experiments_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert SimulatedSp(tmp_path / "nowhere", experiment=False)("tick") == (1, "")
    assert "not a directory" in capsys.readouterr().err


def test_results_say_what_each_tick_did() -> None:
    tick = Tick(4, CLOSES[3] + timedelta(minutes=15), CLOSES[4] + timedelta(minutes=15))
    ticks = [
        TickResult("a", tick, skipped=True),
        TickResult("b", tick, fills=1, rejections=2, error="timed out", missing=(KO,)),
    ]
    assert render_results(Report(ticks, [RunFailure("c", "bad kind")])) == [
        "a tick 4 at 2026-11-30T21:15:00Z: skipped, its decision window had passed",
        "b tick 4 at 2026-11-30T21:15:00Z: 1 fill, 2 rejected",
        "  held: timed out",
        "  missing from the capture: KO",
        "c: not ticked: bad kind",
    ]
    assert render_results(Report([], [])) == ["no tick is due"]
    assert render_results(Report([], [RunFailure("c", "bad kind")])) == ["c: not ticked: bad kind"]


def test_a_run_whose_kind_is_unknown_fails_alone(simulated: SimulatedSp) -> None:
    assert simulated("run", "create")[0] == 0
    config = simulated.experiments / "sim" / "experiment.toml"
    config.write_text(config.read_text(encoding="utf-8").replace("equal-weight", "no-such-kind"))
    simulated.clock.current = CLOSES[3] + timedelta(minutes=16)
    status, text = simulated("tick")
    assert status == 1
    lines = text.splitlines()
    assert lines[:2] == [
        "sim.index tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected",
        "sim.random tick 1 at 2026-11-30T21:15:00Z: 3 fills, 0 rejected",
    ]
    assert lines[2].startswith("sim.picker.1: not ticked: ")
    assert "unknown picker kind 'no-such-kind'" in lines[2]
