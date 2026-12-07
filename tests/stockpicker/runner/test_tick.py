"""The tick runner end to end: saved packages and opening prices, a fake clock, the fake
`claude` and the baselines."""

import fcntl
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Tick
from stockpicker.ledger.events import FILL, LATE, Event, LedgerError, tick_event
from stockpicker.ledger.replay import state_at
from stockpicker.ledger.store import Ledger
from stockpicker.runner.tick import TICK_LOCK, Outcome, RunnerError, run_due, tick_runs
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.runner.kinds import CALLS, SLOW, WEDGED
from tests.stockpicker.runner.simulated import (
    AAPL,
    HOUR,
    NO_PICKERS,
    OPENS,
    PICKER,
    START,
    TICKS,
    Simulation,
    untimed,
    write_experiment,
)

STEPS = ["tick", "package", "snapshot", "valuation", "briefing", "orders"]
OPEN_1 = TICKS[0] + HOUR


def steps(events: list[Event]) -> list[str]:
    return [e.step for e in events]


def outcomes(results: list[Any]) -> list[tuple[str, int, Outcome]]:
    return [(r.run, r.tick.sequence, r.outcome) for r in results]


def only(root: Path, kind: str, settings: str = "") -> Path:
    """An experiment of one baseline of the kind, named `only`."""
    baseline = f'\n[baselines.only]\nkind = "{kind}"\n{settings}'
    return write_experiment(root / "experiments", pickers=NO_PICKERS, baselines=baseline)


def test_a_slow_run_does_not_make_the_runs_after_it_late(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(
        tmp_path / "experiments",
        pickers=NO_PICKERS,
        baselines='\n[baselines.aslow]\nkind = "test-slow"\n\n[baselines.index]\n'
        'kind = "buy-and-hold-index"\n',
    )
    sim = Simulation(tmp_path, data_dir, experiment)
    slow, index = sim.runs
    assert sorted(sim.runs) == [slow, index]  # the slow run ticks first
    SLOW[:] = [sim]
    try:
        decided = sim.decide(TICKS[0])
    finally:
        SLOW.clear()
    assert outcomes(decided) == [(slow, 1, Outcome.UNFILLED), (index, 1, Outcome.UNFILLED)]


def test_a_live_tick_decides_at_the_cutoff_and_fills_at_the_open(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    lean, index, _ = sim.runs
    decided = sim.decide(TICKS[0])
    assert sorted(outcomes(decided)) == sorted((run, 1, Outcome.UNFILLED) for run in sim.runs)
    assert {r.session_open for r in decided} == {OPEN_1}
    assert steps(sim.events(lean, 1)) == [*STEPS, "session"]
    assert steps(sim.events(index, 1)) == STEPS
    filled = sim.fill(TICKS[0])
    assert sorted(outcomes(filled)) == sorted((run, 1, Outcome.FILLED) for run in sim.runs)
    assert [r.fills for r in filled] == [3, 3, 3]
    for run in sim.runs:
        events = sim.events(run, 1)
        assert steps(events)[-1] == "execution"
        execution = events[-1].data
        assert (execution["fills"], execution["session_open"]) == (3, format_instant(OPEN_1))
        # The run was valued at the package's last closes, before trading, and filled at
        # the saved opening prices of the next session.
        snapshot = next(e for e in events if e.step == "snapshot").data["prices"]
        assert snapshot == {"AAPL": "10.00000000", "KO": "30.00000000", "MSFT": "20.00000000"}
        for fill in (e.data for e in events if e.kind == FILL):
            assert Decimal(fill["price"]) == OPENS[OPEN_1][fill["symbol"]]
    # The picker was briefed at the cutoff, before the open.
    briefing = next(e for e in sim.events(lean, 1) if e.step == "briefing")
    assert briefing.data["now"] == format_instant(TICKS[0])
    assert sim.run() == []  # nothing more is due


def test_every_tick_records_the_four_ids_and_its_repeat(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(
        tmp_path / "experiments", pickers=PICKER.replace("repeats = 1", "repeats = 2")
    )
    sim = Simulation(tmp_path, data_dir, experiment)
    sim.live(TICKS[0])
    collected = sim.collect(TICKS[0]).package
    pickers = {p.name: p.id for p in sim.config.pickers}
    seen = set()
    for run in sim.runs:
        start = sim.events(run, 0)[0].data
        package = next(e for e in sim.events(run, 1) if e.step == "package").data
        assert package == {
            "package": collected.id,
            "universe": collected.universe_id,
            "price_set": collected.price_set,
            "research_set": collected.research_set,
            "picker": pickers[start["name"]],
            "repeat": start["repeat"],
            "replay": False,
        }
        seen.add((start["name"], package["repeat"]))
    assert seen == {("lean", 1), ("lean", 2), ("index", 1), ("random", 1)}


def test_two_runs_at_one_package_are_served_byte_identical_files(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first session crashes, with no retry, so one repeat holds cash at tick 1 and
    # the other buys: at tick 2 their portfolios differ.
    fake = install(tmp_path, monkeypatch, "crash,ok")
    pickers = PICKER.replace("repeats = 1", "repeats = 2").replace("retries = 2", "retries = 0")
    experiment = write_experiment(
        tmp_path / "experiments", pickers=pickers, baselines="\n[baselines]\n"
    )
    sim = Simulation(tmp_path, data_dir, experiment)
    sim.step()
    sim.step()
    held = [state_at(sim.ledger, run).portfolio for run in sim.runs]
    assert held[0] != held[1]
    first, second = fake.calls()[2:]
    for part in ("files", "research", "price_files"):
        assert first[part] == second[part]
    assert first["research"]
    assert {"AAPL.csv", "KO.csv", "MSFT.csv", "summary.csv"} <= set(first["price_files"])
    assert first["notes.md"] != second["notes.md"]
    assert first["cwd"] != second["cwd"]


def test_a_tick_with_no_package_does_not_run(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(tmp_path, data_dir)
    sim.capture(TICKS[0] - timedelta(minutes=30))
    sim.clock.current = TICKS[0] + timedelta(minutes=1)
    waiting = sim.run()
    assert sorted(outcomes(waiting)) == sorted((run, 1, Outcome.NO_PACKAGE) for run in sim.runs)
    for run in sim.runs:
        assert [e.tick for e in sim.events(run)] == [0]
    # Collected later in the window, it runs.
    sim.clock.current = TICKS[0] + timedelta(minutes=20)
    sim.collect(TICKS[0])
    assert {r.outcome for r in sim.run()} == {Outcome.UNFILLED}


def test_a_live_run_consumes_the_newest_package_and_skips_older_ones(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    sim.capture(TICKS[2] - timedelta(minutes=30))
    sim.clock.current = TICKS[2] - timedelta(minutes=20)
    for instant in TICKS[:2]:
        sim.collect(instant)
    decided, filled = sim.live(TICKS[2])
    lean = sim.runs[0]
    assert [(r.tick.sequence, r.outcome) for r in decided if r.run == lean] == [
        (1, Outcome.SKIPPED),
        (2, Outcome.SKIPPED),
        (3, Outcome.UNFILLED),
    ]
    assert [e.data["skipped"] for e in sim.events(lean) if e.kind == "tick"] == [True, True, False]
    assert steps(sim.events(lean, 1)) == ["tick"]
    assert [(r.tick.sequence, r.fills) for r in filled if r.run == lean] == [(3, 3)]
    package = next(e for e in sim.events(lean, 3) if e.step == "package")
    assert package.at == TICKS[2]


def test_a_decided_tick_waits_for_its_opening_prices_and_holds_back_later_ticks(
    tmp_path: Path, data_dir: Path
) -> None:
    CALLS.clear()
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "test-undecided"))
    (run,) = sim.runs
    assert outcomes(sim.decide(TICKS[0])) == [(run, 1, Outcome.UNFILLED)]
    # The next day's package is saved, but tick 1 has not filled: tick 2 waits for it.
    assert outcomes(sim.decide(TICKS[1])) == [(run, 1, Outcome.UNFILLED)]
    assert [e.tick for e in sim.events(run)][-1] == 1
    # Once tick 1's opening prices are saved it fills, without deciding again, then tick 2
    # runs, still in its window.
    sim.collector().fills(TICKS[0])
    assert outcomes(sim.run()) == [(run, 1, Outcome.FILLED), (run, 2, Outcome.UNFILLED)]
    assert [(run, 1), (run, 2)] == CALLS


def test_replay_runs_walk_the_saved_packages_in_order_and_are_marked(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, start=None)
    sim.clock.current = TICKS[4] - timedelta(hours=2)
    for instant in TICKS[:3]:
        sim.collect(instant)
    runs = sim.create(START, replay=True)
    first = sim.run()
    for run in runs:
        assert [(r.tick.sequence, r.outcome) for r in first if r.run == run] == [
            (1, Outcome.FILLED),
            (2, Outcome.FILLED),
            (3, Outcome.FILLED),
            (4, Outcome.NO_PACKAGE),
        ]
        assert sim.events(run, 0)[0].data["replay"] is True
        packages = [e for e in sim.events(run) if e.step == "package"]
        assert [e.at for e in packages] == list(TICKS[:3])
        assert all(e.data["replay"] is True for e in packages)
        sessions = [e.data["session_open"] for e in sim.events(run) if e.step == "execution"]
        assert sessions == [format_instant(t + HOUR) for t in TICKS[:3]]
    # Its decision windows long past, a replay run still waits for the next package.
    sim.collect(TICKS[3])
    assert {(r.tick.sequence, r.outcome) for r in sim.run()} == {(4, Outcome.FILLED)}


def test_a_live_run_is_never_turned_into_a_replay_run(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(tmp_path, data_dir)
    with pytest.raises(
        ValueError, match=r"run lean-r1-[0-9a-f]{8} exists, and is not a replay run"
    ):
        sim.create(START, replay=True)
    assert all(sim.events(run, 0)[0].data["replay"] is False for run in sim.runs)
    # From another start, replay runs of the same configurations are other runs.
    sim.clock.current = TICKS[1]
    replayed = sim.create(START - timedelta(days=1), replay=True)
    assert not set(sim.runs[:3]) & set(replayed)


def test_an_interrupted_tick_resumes_without_deciding_or_trading_twice(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = Simulation(tmp_path / "clean", data_dir / "clean")
    clean.step()
    clean.step()
    sim = Simulation(tmp_path / "interrupted", data_dir / "interrupted")
    sim.step()
    lean = sim.runs[0]
    record = Ledger.record

    def crash_after_one_fill(ledger: Ledger, event: Event) -> bool:
        written = record(ledger, event)
        if (event.run, event.tick, event.kind) == (lean, 2, FILL):
            raise RuntimeError("the process died")
        return written

    monkeypatch.setattr(Ledger, "record", crash_after_one_fill)
    with pytest.raises(RuntimeError, match="the process died"):
        sim.step()
    monkeypatch.undo()
    assert steps(sim.events(lean, 2))[-1].startswith("fill/")
    sim.clock.current += timedelta(minutes=10)
    resumed = sim.run()
    assert (lean, 2, Outcome.FILLED) in outcomes(resumed)
    assert {r.outcome for r in resumed} == {Outcome.FILLED}
    for run in sim.runs:
        assert untimed(sim.events(run)) == untimed(clean.events(run))


def test_a_resumed_tick_reuses_the_recorded_decision(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    CALLS.clear()
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "test-undecided"))
    record = Ledger.record

    def crash_on_fill(ledger: Ledger, event: Event) -> bool:
        if event.kind == FILL:
            raise RuntimeError("the process died")
        return record(ledger, event)

    monkeypatch.setattr(Ledger, "record", crash_on_fill)
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    assert sim.run()[0].fills == 1
    assert [(sim.runs[0], 1)] == CALLS


def test_a_live_tick_resumed_after_its_window_is_not_decided_late(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    CALLS.clear()
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "test-undecided"))
    (run,) = sim.runs
    record = Ledger.record

    def crash_before_deciding(ledger: Ledger, event: Event) -> bool:
        if event.step == "briefing":
            raise RuntimeError("the process died")
        return record(ledger, event)

    monkeypatch.setattr(Ledger, "record", crash_before_deciding)
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    (held,) = sim.fill(TICKS[0])  # after the open, past the window
    assert (held.outcome, held.fills, held.error) == (Outcome.FILLED, 0, LATE)
    orders = next(e for e in sim.events(run, 1) if e.step == "orders")
    assert (orders.data["orders"], orders.data["error"]) == ([], LATE)
    assert CALLS == []


def test_a_picker_that_cannot_decide_holds_and_keeps_its_notes(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "test-undecided"))
    (run,) = sim.runs
    assert sim.step()[0].fills == 1
    held = sim.step()[0]
    assert (held.fills, held.error) == (0, "no answer; my notes said 'remember AAPL'")
    orders = next(e for e in sim.events(run, 2) if e.step == "orders")
    assert orders.data == {
        "picker": sim.config.pickers[0].id,
        "kind": "test-undecided",
        "orders": [],
        "notes": "remember AAPL",
        "error": "no answer; my notes said 'remember AAPL'",
    }
    assert steps(sim.events(run, 2))[-1] == "execution"
    assert state_at(sim.ledger, run).portfolio.positions.keys() == {AAPL}


def test_what_a_pickers_sessions_did_is_recorded_after_its_decision(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "test-sessions"))
    (run,) = sim.runs
    sim.step()
    sim.step()
    first, second = (sim.events(run, tick) for tick in (1, 2))
    assert steps(first) == [*STEPS, "session", "fill/AAPL", "execution"]
    assert steps(second) == [*STEPS, "session", "execution"]
    assert [e.data for e in (*first, *second) if e.kind == "session"] == [
        {"outcome": "orders", "attempts": 2},
        {"outcome": "usage-limit", "attempts": 1},
    ]


def test_a_removed_configuration_s_runs_are_no_longer_ticked(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    lean, index, random = sim.runs
    sim.step()
    config = sim.experiment / "experiment.toml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text[: text.index("[baselines.random]")], encoding="utf-8")
    sim.reload()
    assert sorted(r.run for r in sim.step()) == sorted([lean, index])
    assert [e.tick for e in sim.events(random)][-1] == 1


def test_a_run_whose_picker_cannot_be_built_fails_alone(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(
        tmp_path / "experiments",
        pickers=NO_PICKERS,
        baselines='\n[baselines.wedged]\nkind = "test-wedged"\n\n[baselines.index]\n'
        'kind = "buy-and-hold-index"\n',
    )
    sim = Simulation(tmp_path, data_dir, experiment)
    wedged, index = sim.runs
    WEDGED.append(True)
    try:
        sim.clock.current = TICKS[0] + timedelta(minutes=1)
        sim.capture(TICKS[0] - timedelta(minutes=30))
        sim.collect(TICKS[0])
        report = sim.report()
    finally:
        WEDGED.clear()
    assert outcomes(report.ticks) == [(index, 1, Outcome.UNFILLED)]
    (failure,) = report.failures
    assert failure.run == wedged
    assert "kind: wedged" in failure.error


def test_an_experiment_on_an_undefined_universe_is_refused(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(tmp_path, data_dir)
    sim.capture(TICKS[0] - timedelta(minutes=30))
    sim.clock.current = TICKS[0] + timedelta(minutes=1)
    sim.collect(TICKS[0])
    other = replace(sim.config, name="other", universe="nowhere")
    # Listed after a runnable experiment, it still stops the call before any run ticks.
    inputs = replace(sim.inputs, experiments={"sim": sim.config, "other": other})
    with pytest.raises(RunnerError, match="names universe 'nowhere', which is not defined"):
        run_due(inputs)
    assert all([e.tick for e in sim.events(run)] == [0] for run in sim.runs)


def test_only_one_tick_runner_works_on_a_data_directory(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(tmp_path, data_dir)
    with (data_dir / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(RunnerError, match="another run is in progress"):
            run_due(sim.inputs)
    assert sim.step()


def recorded_tick(sim: Simulation, run: str) -> Tick:
    """Records tick 1 begun at its cutoff, the clock just after; returns it."""
    sim.clock.current = TICKS[0] + timedelta(minutes=1)
    tick = Tick(1, TICKS[0], TICKS[1])
    sim.ledger.record(tick_event(run, tick, skipped=False))
    return tick


def test_a_recorded_decision_that_cannot_be_read_back_is_a_ledger_error(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "equal-weight"))
    (run,) = sim.runs
    sim.capture(TICKS[0] - timedelta(minutes=30))
    tick = recorded_tick(sim, run)
    sim.collect(TICKS[0])
    bad = {"orders": [{"symbol": "AAPL"}], "notes": ""}
    sim.ledger.record(Event(run, 1, "orders", "orders", tick.as_of, bad))
    with pytest.raises(LedgerError, match="bad orders event"):
        sim.run()


def test_a_begun_tick_whose_package_is_gone_is_a_ledger_error(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "equal-weight"))
    (run,) = sim.runs
    recorded_tick(sim, run)
    with pytest.raises(LedgerError, match="its package is gone"):
        sim.run()


def test_a_tick_event_that_cannot_be_read_back_is_a_ledger_error(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "equal-weight"))
    (run,) = sim.runs
    sim.ledger.record(Event(run, 1, "tick", "tick", TICKS[0], {"skipped": False}))
    with pytest.raises(LedgerError, match="bad tick event"):
        sim.run()


def test_a_conflicting_ledger_fails_the_run_alone(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(tmp_path, data_dir, only(tmp_path, "equal-weight"))
    (run,) = sim.runs
    tick = recorded_tick(sim, run)
    sim.capture(TICKS[0] - timedelta(minutes=30))
    sim.collect(TICKS[0])
    sim.ledger.record(Event(run, 1, "package", "package", tick.as_of, {"package": "other"}))
    report = sim.report()
    assert report.ticks == []
    assert [f.run for f in report.failures] == [run]


def test_a_caller_holding_the_lock_ticks_only_the_runs_it_selects(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(tmp_path, data_dir)
    lean, index, random = sim.runs
    sim.decide(TICKS[0])
    sim.clock.current = TICKS[0] + HOUR + timedelta(hours=1)
    sim.collector().fills(TICKS[0])
    with (data_dir / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunnerError, match="another run is in progress"):
            run_due(sim.inputs)
        report = tick_runs(sim.inputs, lambda run: run.run == index)
    assert outcomes(report.ticks) == [(index, 1, Outcome.FILLED)]
    assert "execution" not in steps(sim.events(lean, 1))
    assert random in sim.runs
