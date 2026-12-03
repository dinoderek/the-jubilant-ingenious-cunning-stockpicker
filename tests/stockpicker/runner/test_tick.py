"""The tick runner end to end: a fake clock, fixture bars and the baselines."""

import fcntl
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.config import load_experiment
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import PriceSnapshot, TargetWeightOrder, Tick
from stockpicker.data.store import MarketStore
from stockpicker.ledger.events import FILL, Event, LedgerError, tick_event
from stockpicker.ledger.replay import state_at
from stockpicker.ledger.store import Ledger
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerError, PickerSetup, Research
from stockpicker.pickers.registry import register
from stockpicker.runner.tick import LATE, TICK_LOCK, UNCAPTURED, RunnerError, run_due
from tests.stockpicker.data.fakes import FakeSource, bar, history
from tests.stockpicker.runner.simulated import (
    AAPL,
    CLOSES,
    HISTORIES,
    INTERVAL,
    KO,
    MSFT,
    NO_BASELINES,
    SESSION,
    Simulation,
    untimed,
    write_experiment,
)

STEPS = ["tick", "capture", "snapshot", "valuation", "research-set", "briefing", "orders"]


def steps(events: list[Event]) -> list[str]:
    return [e.step for e in events]


def fill_ticks(sim: Simulation, run: str) -> list[int]:
    return sorted({e.tick for e in sim.events(run) if e.kind == FILL})


@pytest.mark.parametrize("cadence", [SESSION, INTERVAL], ids=["session", "five-minutes"])
def test_a_multi_tick_run_records_every_step_at_either_cadence(
    tmp_path: Path, data_dir: Path, cadence: str
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path, cadence=cadence))
    assert sim.runs == ["sim.picker.1", "sim.index", "sim.random"]
    for sequence in range(1, 7):
        results = sim.step()
        assert [(r.run, r.tick.sequence, r.skipped) for r in results] == [
            (run, sequence, False) for run in sim.runs
        ]
        assert all(r.error is None and r.rejections == 0 and r.missing == () for r in results)
    for run in sim.runs:
        for sequence in range(1, 7):
            recorded = steps(sim.events(run, sequence))
            fills = [s for s in recorded if s.startswith("fill/")]
            assert recorded == [*STEPS, *fills, "execution"]
        state = state_at(sim.ledger, run)
        assert state.tick == 6
        assert state.value is not None
        assert state.value.amount > 0
    # The index buys once; the others trade at the first tick and again as prices move.
    assert fill_ticks(sim, "sim.index") == [1]
    assert len(fill_ticks(sim, "sim.picker.1")) > 1
    assert len(fill_ticks(sim, "sim.random")) > 1


@pytest.mark.parametrize("cadence", [SESSION, INTERVAL], ids=["session", "five-minutes"])
def test_running_again_records_nothing_new(tmp_path: Path, data_dir: Path, cadence: str) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path, cadence=cadence))
    sim.step()
    sim.step()
    before = sim.ledger_bytes()
    assert sim.run() == []
    assert sim.run() == []
    assert sim.ledger_bytes() == before


def test_an_interrupted_tick_resumes_without_trading_twice(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = write_experiment(tmp_path)
    clean = Simulation(data_dir / "clean", experiment)
    clean.step()
    clean.step()
    sim = Simulation(data_dir / "interrupted", experiment)
    sim.step()
    record = Ledger.record

    def crash_after_one_fill(ledger: Ledger, event: Event) -> bool:
        written = record(ledger, event)
        if (event.run, event.tick, event.kind) == ("sim.picker.1", 2, FILL):
            raise RuntimeError("the process died")
        return written

    monkeypatch.setattr(Ledger, "record", crash_after_one_fill)
    with pytest.raises(RuntimeError, match="the process died"):
        sim.step()
    monkeypatch.undo()
    assert steps(sim.events("sim.picker.1", 2))[-1].startswith("fill/")
    # Resumed later in the window: the other runs share the recorded capture.
    sim.clock.current += timedelta(minutes=10)
    resumed = sim.run()
    assert [(r.run, r.tick.sequence) for r in resumed] == [
        ("sim.picker.1", 2),
        ("sim.index", 2),
        ("sim.random", 2),
    ]
    for run in sim.runs:
        assert untimed(sim.events(run)) == untimed(clean.events(run))


def edit_config(experiment: Path, old: str, new: str) -> None:
    config = experiment / "experiment.toml"
    text = config.read_text(encoding="utf-8")
    assert old in text
    config.write_text(text.replace(old, new), encoding="utf-8")


def crash_before(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """Makes the ledger fail before recording `sim.picker.1`'s first `kind` event of tick 2."""
    record = Ledger.record

    def crash(ledger: Ledger, event: Event) -> bool:
        if (event.run, event.tick, event.kind) == ("sim.picker.1", 2, kind):
            raise RuntimeError("the process died")
        return record(ledger, event)

    monkeypatch.setattr(Ledger, "record", crash)


@pytest.mark.parametrize(
    "case",
    [
        ("capture", ["tick", "execution"], UNCAPTURED),
        ("research-set", [s for s in STEPS if s != "research-set"] + ["execution"], LATE),
        ("orders", [*STEPS, "execution"], LATE),
    ],
    ids=["before-capture", "before-research", "before-decision"],
)
def test_a_tick_resumed_after_its_window_is_not_captured_or_decided_late(
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, list[str], str],
) -> None:
    kind, recorded, error = case
    sim = Simulation(data_dir, write_experiment(tmp_path))
    sim.step()
    crash_before(monkeypatch, kind)
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    captures = len(sim.source.calls)
    sim.clock.current = sim.events("sim.picker.1", 2)[0].at + timedelta(hours=4, minutes=1)
    results = sim.run()
    assert [(r.run, r.tick.sequence, r.skipped, r.fills, r.error) for r in results] == [
        ("sim.picker.1", 2, False, 0, error),
        ("sim.index", 2, True, 0, None),
        ("sim.random", 2, True, 0, None),
    ]
    assert len(sim.source.calls) == captures
    events = sim.events("sim.picker.1", 2)
    assert steps(events) == recorded
    if kind == "capture":
        assert events[-1].data == {"fills": 0, "note": UNCAPTURED, "rejections": []}
    else:
        orders = next(e for e in events if e.step == "orders")
        assert (orders.data["orders"], orders.data["error"]) == ([], LATE)
    assert sim.run() == []


def test_a_decision_recorded_in_its_window_still_fills_after_it(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    sim.step()
    crash_before(monkeypatch, FILL)
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    sim.clock.current = sim.events("sim.picker.1", 2)[0].at + timedelta(hours=5)
    resumed = sim.run()[0]
    assert (resumed.run, resumed.tick.sequence, resumed.error) == ("sim.picker.1", 2, None)
    assert resumed.fills > 0


def test_a_resumed_tick_keeps_its_recorded_snapshot(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    sim.step()
    crash_before(monkeypatch, "valuation")
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    snapshot = sim.events("sim.picker.1", 2)[2]
    assert snapshot.data["prices"]["AAPL"] == "11.00000000"
    # A capture running alongside stores a revised bar fetched before the snapshot instant.
    revised = sim.clock.current - timedelta(seconds=1)
    MarketStore(sim.data).write({AAPL: history(bar(CLOSES[4], "99"))}, revised, "other")
    assert sim.run()[0].tick.sequence == 2
    fills = [e for e in sim.events("sim.picker.1", 2) if e.step == "fill/AAPL"]
    assert [f.data["price"] for f in fills] == ["11.00000000"]


def test_runs_sharing_a_capture_share_its_snapshot(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    record = Ledger.record

    def revise_after_the_first_snapshot(ledger: Ledger, event: Event) -> bool:
        written = record(ledger, event)
        if (event.run, event.step) == ("sim.picker.1", "snapshot"):
            # A capture running alongside stores a bar fetched before the capture finished.
            fetched = sim.clock.current - timedelta(seconds=1)
            MarketStore(sim.data).write({AAPL: history(bar(CLOSES[3], "99"))}, fetched, "other")
        return written

    monkeypatch.setattr(Ledger, "record", revise_after_the_first_snapshot)
    sim.step()
    snapshots = [sim.events(run, 1)[2] for run in sim.runs]
    assert {s.step for s in snapshots} == {"snapshot"}
    assert [s.data for s in snapshots[1:]] == [snapshots[0].data] * 2


def test_every_due_tick_in_its_window_runs_at_one_capture(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path, cadence=INTERVAL))
    sim.step()
    calls = len(sim.source.calls)
    sim.clock.current += timedelta(minutes=31)
    results = sim.run()
    assert len(sim.source.calls) == calls + 1
    for run in sim.runs:
        ticks = [r.tick.sequence for r in results if r.run == run and not r.skipped]
        assert ticks == [2, 3, 4, 5, 6]
    captures = {
        e.data["as_of"]
        for run in sim.runs
        for e in sim.events(run)
        if e.tick > 1 and e.step == "capture"
    }
    assert captures == {format_instant(sim.clock.current)}


def test_each_decision_records_the_config_it_was_made_under(tmp_path: Path, data_dir: Path) -> None:
    experiment = write_experiment(tmp_path)
    sim = Simulation(data_dir, experiment)
    sim.step()
    first = sim.config.fingerprint
    edit_config(experiment, "trade_cost_bps = 5", "trade_cost_bps = 6")
    sim.reload()
    assert sim.config.fingerprint != first
    sim.step()
    for run in sim.runs:
        decisions = [e for e in sim.events(run) if e.step == "orders"]
        assert [d.data["config"] for d in decisions] == [first, sim.config.fingerprint]


def test_a_run_a_config_edit_wedges_fails_alone_until_reverted(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = write_experiment(tmp_path)
    sim = Simulation(data_dir, experiment)
    sim.step()
    crash_before(monkeypatch, FILL)
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    edit_config(experiment, "max_position_weight = 0.5", "max_position_weight = 0.4")
    sim.reload()
    report = sim.report()
    assert [f.run for f in report.failures] == ["sim.picker.1"]
    assert "briefing already holds a different event" in report.failures[0].error
    assert [(r.run, r.tick.sequence) for r in report.ticks] == [("sim.index", 2), ("sim.random", 2)]
    edit_config(experiment, "max_position_weight = 0.4", "max_position_weight = 0.5")
    sim.reload()
    assert [(r.run, r.tick.sequence) for r in sim.run()] == [("sim.picker.1", 2)]


def test_a_missed_decision_window_is_recorded_as_skipped(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    # Tick 1 was due at 21:15 on 30 November; its 4h window has long passed.
    sim.clock.current = CLOSES[4] + timedelta(minutes=16)
    results = sim.run()
    assert [(r.run, r.tick.sequence, r.skipped) for r in results] == [
        (run, sequence, sequence == 1) for run in sim.runs for sequence in (1, 2)
    ]
    for run in sim.runs:
        skipped = sim.events(run, 1)
        assert [(e.step, e.data["skipped"]) for e in skipped] == [("tick", True)]
        assert steps(sim.events(run, 2))[: len(STEPS)] == STEPS
    assert sim.run() == []


def test_missing_and_unpriced_symbols_are_recorded(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    sim.source = FakeSource(HISTORIES, drops=[{KO}])
    results = sim.step()
    assert {r.missing for r in results} == {(KO,)}
    capture = sim.events("sim.picker.1", 1)[1]
    assert capture.data["missing"] == capture.data["unpriced"] == ["KO"]
    assert capture.data["stale"] == []
    orders = next(e for e in sim.events("sim.picker.1", 1) if e.step == "orders")
    assert [o["symbol"] for o in orders.data["orders"]] == ["AAPL", "MSFT"]


def test_a_stale_price_is_recorded(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    sim.step()
    sim.source = FakeSource(HISTORIES, drops=[{MSFT}])
    sim.step()
    capture = sim.events("sim.index", 2)[1]
    assert capture.data["missing"] == capture.data["stale"] == ["MSFT"]
    assert capture.data["unpriced"] == []


CALLS: list[tuple[str, int]] = []


@register("test-undecided")
class Undecided:
    """Decides at its first tick, then cannot."""

    def __init__(self, setup: PickerSetup):
        setup.spec.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        CALLS.append((briefing.run, briefing.tick))
        if briefing.tick > 1:
            raise PickerError(f"no answer; my notes said {notes!r}")
        orders = (TargetWeightOrder(AAPL, Decimal("0.5"), "a hunch"),)
        return Decision(orders, "remember AAPL")


def test_a_picker_that_cannot_decide_holds_and_keeps_its_notes(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(
        data_dir, write_experiment(tmp_path, picker="test-undecided", baselines=NO_BASELINES)
    )
    assert sim.step()[0].fills == 1
    held = sim.step()[0]
    assert (held.fills, held.error) == (0, "no answer; my notes said 'remember AAPL'")
    orders = next(e for e in sim.events("sim.picker.1", 2) if e.step == "orders")
    assert orders.data == {
        "picker": "test-undecided",
        "config": sim.config.fingerprint,
        "orders": [],
        "notes": "remember AAPL",
        "error": "no answer; my notes said 'remember AAPL'",
    }
    assert state_at(sim.ledger, "sim.picker.1").portfolio.positions.keys() == {AAPL}


def test_a_resumed_tick_reuses_the_recorded_decision(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = Simulation(
        data_dir, write_experiment(tmp_path, picker="test-undecided", baselines=NO_BASELINES)
    )
    record = Ledger.record

    def crash_on_fill(ledger: Ledger, event: Event) -> bool:
        if event.kind == FILL:
            raise RuntimeError("the process died")
        return record(ledger, event)

    monkeypatch.setattr(Ledger, "record", crash_on_fill)
    CALLS.clear()
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    assert sim.run()[0].fills == 1
    assert CALLS == [("sim.picker.1", 1)]


def test_only_one_tick_runner_works_on_a_data_directory(tmp_path: Path, data_dir: Path) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path))
    with (data_dir / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(RunnerError, match="another sp tick is running"):
            run_due(sim.inputs)
    assert sim.step()


def test_a_run_its_experiment_no_longer_asks_for_is_not_ticked(
    tmp_path: Path, data_dir: Path
) -> None:
    experiment = write_experiment(tmp_path)
    sim = Simulation(data_dir, experiment)
    shrunk = write_experiment(tmp_path / "shrunk", baselines=NO_BASELINES)
    sim.inputs = replace(sim.inputs, experiments={"sim": load_experiment(shrunk)})
    assert [r.run for r in sim.step()] == ["sim.picker.1"]


@pytest.mark.parametrize(
    ("step", "data", "message"),
    [
        ("capture", {"as_of": "soon"}, "bad capture event"),
        ("orders", {"orders": [{"symbol": "AAPL"}], "notes": ""}, "bad orders event"),
    ],
)
def test_a_recorded_step_that_cannot_be_read_back_is_a_ledger_error(
    tmp_path: Path, data_dir: Path, step: str, data: dict[str, object], message: str
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path, baselines=NO_BASELINES))
    at = sim.next_due()
    sim.clock.current = at + timedelta(minutes=1)
    tick = Tick(1, at, at + timedelta(days=1))
    sim.ledger.record(tick_event("sim.picker.1", tick, skipped=False))
    sim.ledger.record(Event("sim.picker.1", 1, step, step, at, data))
    with pytest.raises(LedgerError, match=message):
        sim.run()


def test_a_tick_event_that_cannot_be_read_back_is_a_ledger_error(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(data_dir, write_experiment(tmp_path, baselines=NO_BASELINES))
    at = sim.next_due()
    sim.ledger.record(Event("sim.picker.1", 1, "tick", "tick", at, {"skipped": False}))
    with pytest.raises(LedgerError, match="bad tick event"):
        sim.run()


@register("test-sessions")
class WithSessions:
    """Reports model sessions: deciding at its first tick, failing at its second."""

    def __init__(self, setup: PickerSetup):
        setup.spec.table().done()

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        if briefing.tick > 1:
            raise PickerError("limit", session={"outcome": "usage-limit", "attempts": 1})
        orders = (TargetWeightOrder(AAPL, Decimal("0.5"), "a hunch"),)
        return Decision(orders, "n", session={"outcome": "orders", "attempts": 2})


def test_what_a_pickers_sessions_did_is_recorded_after_its_decision(
    tmp_path: Path, data_dir: Path
) -> None:
    sim = Simulation(
        data_dir, write_experiment(tmp_path, picker="test-sessions", baselines=NO_BASELINES)
    )
    sim.step()
    sim.step()
    first, second = (sim.events("sim.picker.1", tick) for tick in (1, 2))
    assert steps(first) == [*STEPS, "session", "fill/AAPL", "execution"]
    assert steps(second) == [*STEPS, "session", "execution"]
    assert [e.data for e in (*first, *second) if e.kind == "session"] == [
        {"outcome": "orders", "attempts": 2},
        {"outcome": "usage-limit", "attempts": 1},
    ]
