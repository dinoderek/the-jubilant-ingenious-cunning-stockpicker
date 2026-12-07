"""`sp run` end to end on a fake source, the fake `claude` and a fake clock."""

from __future__ import annotations

import fcntl
import io
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.cli import main
from stockpicker.cli.run import render_summary, run_command
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Tick
from stockpicker.data.capture import Pacing
from stockpicker.data.fills import SETTLE
from stockpicker.data.source import SourceError
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.orchestrate import Span, Summary
from stockpicker.runner.tick import TICK_LOCK, Outcome, TickResult
from tests.stockpicker.data.fakes import FakeMarket, FakeOpens, FakeSource, FakeTime
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, install
from tests.stockpicker.runner.simulated import (
    HISTORIES,
    HOUR,
    OPENS,
    TICKS,
    untimed,
    write_experiment,
    write_universe,
)

CUTOFF = TICKS[0]
OPEN = CUTOFF + HOUR
BEFORE_CUTOFF = CUTOFF - timedelta(minutes=30)
AFTER_CUTOFF = CUTOFF + timedelta(minutes=1)
AFTER_OPEN = OPEN + SETTLE + timedelta(minutes=1)
REPLAY = ("--from", "2026-12-01T00:00:00Z", "--to", "2026-12-03T13:30:00Z")
LATER = datetime.fromisoformat("2026-12-07T16:00:00+00:00")


@dataclass
class Result:
    code: int
    out: list[str]
    err: list[str]


class Harness:
    """`sp run` on the `sim` experiment and universe, wired to a fake market and clock."""

    def __init__(
        self,
        tmp_path: Path,
        data: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        market: FakeMarket | None = None,
    ):
        self.root = tmp_path
        self.data = data
        self.capsys = capsys
        self.experiment = write_experiment(tmp_path / "experiments")
        write_universe(tmp_path / "universes")
        self.clock = FakeTime(BEFORE_CUTOFF)
        self.market = market or FakeMarket(FakeSource(HISTORIES), FakeOpens(OPENS))
        (tmp_path / "claude").mkdir()
        self.claude: FakeClaude = install(tmp_path / "claude", monkeypatch, "ok")

    def at(self, now: datetime) -> Harness:
        self.clock.current = now
        return self

    def run(self, *args: str, experiment: str = "sim") -> Result:
        pacing = Pacing(self.clock.now, self.clock.sleep)
        command = run_command(lambda calendar: self.market, pacing)
        out = io.StringIO()
        argv = [
            "run",
            experiment,
            "--experiments",
            str(self.root / "experiments"),
            "--universes",
            str(self.root / "universes"),
            *args,
        ]
        self.capsys.readouterr()
        code = main(argv, commands=(command,), out=out)
        return Result(code, out.getvalue().splitlines(), self.capsys.readouterr().err.splitlines())

    def sessions(self) -> tuple[int, ...]:
        """How many picker, researcher, reviewer and cutoff-guard sessions have started."""
        claude = self.claude
        return (
            len(claude.calls()),
            len(claude.research_calls()),
            len(claude.review_calls()),
            len(claude.claims()),
        )

    def files(self) -> dict[str, bytes]:
        """Every file in the data directory, but the lock and the rebuildable index."""
        return {
            str(path.relative_to(self.data)): path.read_bytes()
            for path in sorted(self.data.rglob("*"))
            if path.is_file() and path.name != TICK_LOCK and path.suffix != ".sqlite"
        }

    def events(self, run: str) -> list[Event]:
        return Ledger(DataDir(self.data)).events(run)

    def runs(self) -> list[str]:
        return Ledger(DataDir(self.data)).runs()


@pytest.fixture
def harness(
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Harness:
    return Harness(tmp_path, data_dir, monkeypatch, capsys)


def steps(events: list[Event], tick: int) -> list[str]:
    return [e.step for e in events if e.tick == tick]


def test_a_call_before_the_open_decides_and_the_next_one_after_it_fills(harness: Harness) -> None:
    early = harness.at(BEFORE_CUTOFF).run()
    assert early.code == 0
    assert early.out[:3] == [
        "experiment sim, live, as of 2026-12-01T13:00:00Z",
        "runs: 3, 3 new",
        "capture: 3 symbols, wrote 12 bars and 0 corporate actions",
    ]
    assert early.out[3:] == []  # its first tick is not due yet
    assert harness.sessions() == (0, 0, 0, 0)

    decided = harness.at(AFTER_CUTOFF).run()
    assert decided.code == 0
    assert decided.out[1] == "runs: 3, 0 new"
    assert decided.out[2].startswith("packages: 1 collected, 0 reused")
    assert decided.out[-1] == (
        "tick 2026-12-01T13:30:00Z: 3 runs, 3 decided, not yet filled,"
        " fills at the open, 2026-12-01T14:30:00Z"
    )
    assert not any(line.startswith("capture") for line in decided.out)
    run = harness.runs()[0]
    assert "execution" not in steps(harness.events(run), 1)
    assert harness.sessions()[0] == 1  # one picker session, the Claude configuration's

    filled = harness.at(AFTER_OPEN).run()
    assert filled.code == 0
    assert (
        filled.out[-1] == "tick 2026-12-01T13:30:00Z: 3 runs, 3 filled, 9 fills, 0 rejected orders"
    )
    assert all("execution" in steps(harness.events(r), 1) for r in harness.runs())
    assert harness.sessions()[0] == 1  # the fill decided nothing again


def test_a_second_identical_call_writes_nothing_and_starts_no_session(harness: Harness) -> None:
    harness.at(BEFORE_CUTOFF).run()
    harness.at(AFTER_CUTOFF).run()
    harness.at(AFTER_OPEN).run()
    files, sessions = harness.files(), harness.sessions()
    market_calls = (len(harness.market.bars.calls), len(harness.market.opens.calls))
    again = harness.at(AFTER_OPEN + timedelta(minutes=5)).run()
    assert again.code == 0
    assert again.out[-1] == "nothing to do"
    assert harness.files() == files
    assert harness.sessions() == sessions
    assert (len(harness.market.bars.calls), len(harness.market.opens.calls)) == market_calls


def test_a_source_that_is_down_before_the_cutoff_costs_the_tick_its_package(
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market = FakeMarket(FakeSource(HISTORIES, fail=[0]), FakeOpens(OPENS))
    harness = Harness(tmp_path, data_dir, monkeypatch, capsys, market)
    early = harness.at(BEFORE_CUTOFF).run()
    assert early.code == 1
    assert early.err == [
        "sp run: capture: no bar of AAPL, MSFT, KO for the session closing 2026-11-30T21:00:00Z"
    ]
    # Bars fetched after the cutoff are not what the tick's package may serve.
    late = harness.at(AFTER_CUTOFF).run()
    assert late.code == 1
    assert "collect again" in late.err[0]
    assert late.out[-1] == "tick 2026-12-01T13:30:00Z: 3 runs, 3 waiting for a package"
    assert harness.sessions() == (0, 0, 0, 0)
    # Once the window has passed the tick is skipped, and the call is clean again.
    after = harness.at(AFTER_OPEN).run()
    assert after.code == 0
    assert after.out[-1] == (
        "tick 2026-12-01T13:30:00Z: 3 runs, 3 skipped, past the decision window"
    )


def test_a_live_call_keeps_its_runs_and_adds_those_a_raised_repeat_asks_for(
    harness: Harness,
) -> None:
    harness.at(BEFORE_CUTOFF).run()
    path = harness.experiment / "experiment.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("repeats = 1", "repeats = 2"), encoding="utf-8"
    )
    result = harness.at(BEFORE_CUTOFF + timedelta(minutes=1)).run()
    assert result.out[1] == "runs: 4, 1 new"
    assert len(harness.runs()) == 4


def test_a_range_replays_every_tick_in_it_and_no_later_one(harness: Harness) -> None:
    result = harness.at(LATER).run(*REPLAY)
    assert result.code == 0, result.err
    assert result.out[:2] == [
        "experiment sim, replay from 2026-12-01T00:00:00Z to 2026-12-03T13:30:00Z",
        "runs: 3, 3 new",
    ]
    assert result.out[2] == "packages: 3 collected, 0 reused"
    assert [line.split(": ")[0] for line in result.out[-3:]] == [
        f"tick {t:%Y-%m-%dT%H:%M:%SZ}" for t in TICKS[:3]
    ]
    assert all("3 runs, 3 filled" in line for line in result.out[-3:])
    assert result.out[-3].endswith("3 filled, 9 fills, 0 rejected orders")
    for run in harness.runs():
        events = harness.events(run)
        assert events[0].data["replay"] is True
        assert max(e.tick for e in events) == 3  # the 4th of December's tick is beyond --to
        assert all("execution" in steps(events, tick) for tick in (1, 2, 3))
    assert harness.sessions()[0] == 3  # the Claude configuration decided each tick once


def test_a_repeated_range_writes_nothing_and_starts_no_session(harness: Harness) -> None:
    harness.at(LATER).run(*REPLAY)
    files, sessions = harness.files(), harness.sessions()
    market_calls = (len(harness.market.bars.calls), len(harness.market.opens.calls))
    again = harness.run(*REPLAY)
    assert again.code == 0
    assert again.out[2:] == ["packages: 0 collected, 3 reused", "nothing to do"]
    assert harness.files() == files
    assert harness.sessions() == sessions
    assert (len(harness.market.bars.calls), len(harness.market.opens.calls)) == market_calls


def test_a_longer_range_extends_the_runs_the_shorter_one_made(harness: Harness) -> None:
    harness.at(LATER).run(*REPLAY)
    before = len(harness.runs())
    longer = harness.run("--from", REPLAY[1], "--to", "2026-12-04T13:30:00Z")
    assert longer.code == 0
    assert longer.out[1] == "runs: 3, 0 new"
    assert longer.out[2:4] == [
        "packages: 1 collected, 3 reused",
        f"  2026-12-04T13:30:00Z {longer.out[3].split()[-1]}",
    ]
    assert len(harness.runs()) == before
    assert max(e.tick for e in harness.events(harness.runs()[0])) == 4


def test_an_interrupted_range_resumes_without_deciding_or_trading_twice(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.at(LATER)
    record = Ledger.record
    crashing = {"on": True}

    def crash_after_a_fill(ledger: Ledger, event: Event) -> bool:
        written = record(ledger, event)
        if crashing["on"] and event.tick == 2 and event.kind == "fill":
            raise RuntimeError("the process died")
        return written

    monkeypatch.setattr(Ledger, "record", crash_after_a_fill)
    with pytest.raises(RuntimeError, match="the process died"):
        harness.run(*REPLAY)
    crashing["on"] = False
    decided = harness.sessions()[0]
    resumed = harness.run(*REPLAY)
    assert resumed.code == 0, resumed.err
    assert resumed.out[1] == "runs: 3, 0 new"
    assert harness.sessions()[0] == 3  # the Claude configuration decided each tick once
    assert decided == 2
    clean_data = harness.data / "clean"
    monkeypatch.setenv("STOCKPICKER_DATA", str(clean_data))
    assert harness.run(*REPLAY).code == 0
    for run in harness.runs():
        assert untimed(harness.events(run)) == untimed(Ledger(DataDir(clean_data)).events(run))


def test_a_range_beyond_the_window_fails_before_writing_anything(harness: Harness) -> None:
    result = harness.at(LATER).run("--from", "2026-10-20T00:00:00Z", "--to", "2026-10-22T13:30:00Z")
    assert result.code == 1
    assert result.out == []
    assert "beyond universe sim's collection window" in result.err[0]
    assert harness.files() == {}
    assert harness.sessions() == (0, 0, 0, 0)


def test_a_range_before_the_membership_is_valid_fails_before_writing_anything(
    harness: Harness,
) -> None:
    result = harness.at(LATER).run("--from", "2026-09-01T00:00:00Z", "--to", "2026-09-03T00:00:00Z")
    assert result.code == 1
    assert "valid" in result.err[0]
    assert harness.files() == {}


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            ("--from", "2026-12-03T00:00:00Z", "--to", "2026-12-02T00:00:00Z"),
            "start before it ends",
        ),
        (("--from", "2026-12-06T00:00:00Z", "--to", "2026-12-09T00:00:00Z"), "has not come yet"),
        (("--from", "2026-12-05T00:00:00Z", "--to", "2026-12-06T00:00:00Z"), "has no tick"),
    ],
)
def test_a_range_that_cannot_be_walked_is_refused_with_nothing_written(
    harness: Harness, args: tuple[str, ...], message: str
) -> None:
    result = harness.at(LATER).run(*args)
    assert result.code == 1
    assert message in result.err[0]
    assert harness.files() == {}


def test_a_range_needs_both_ends(harness: Harness) -> None:
    for args in (("--from", REPLAY[1]), ("--to", REPLAY[3])):
        result = harness.run(*args)
        assert (result.code, result.err) == (2, ["sp run: --from and --to go together"])


def test_an_unknown_experiment_or_universe_is_a_request_error(harness: Harness) -> None:
    unknown = harness.run(experiment="nope")
    assert unknown.code == 2
    assert "no experiment 'nope'" in unknown.err[0]
    path = harness.experiment / "experiment.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace('universe = "sim"', 'universe = "far"'),
        encoding="utf-8",
    )
    missing = harness.run()
    assert missing.code == 2
    assert "universe 'far', which is not in" in missing.err[0]
    assert harness.files() == {}


def test_only_one_run_works_on_a_data_directory(harness: Harness) -> None:
    DataDir(harness.data).ensure()
    with (harness.data / TICK_LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = harness.run()
    assert result.code == 1
    assert "another run is in progress" in result.err[0]
    assert harness.runs() == []


def test_a_failed_collection_is_reported_and_the_next_call_completes_it(
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Down(FakeOpens):
        def __init__(self) -> None:
            super().__init__(OPENS)
            self.down = True

        def opening_prices(self, symbols: Any, session_open: datetime) -> Any:
            if self.down:
                raise SourceError("the opening prices are not served")
            return super().opening_prices(symbols, session_open)

    opens = Down()
    harness = Harness(
        tmp_path, data_dir, monkeypatch, capsys, FakeMarket(FakeSource(HISTORIES), opens)
    )
    result = harness.at(LATER).run(*REPLAY)
    assert result.code == 1
    assert any("the opening prices are not served" in line for line in result.err)
    assert result.out[-1].endswith(
        "3 runs, 3 decided, not yet filled, fills at the open, 2026-12-01T14:30:00Z"
    )
    opens.down = False
    sessions = harness.sessions()
    done = harness.run(*REPLAY)
    assert done.code == 0, done.err
    assert done.out[-1].endswith("3 filled, 6 fills, 0 rejected orders")
    assert (
        harness.sessions()[0] == sessions[0] + 2
    )  # the later ticks; the first is not decided again


def _result(run: str, outcome: Outcome, **fields: Any) -> TickResult:
    tick = Tick(1, CUTOFF, CUTOFF + timedelta(days=1))
    return TickResult(run, tick, outcome, **fields)


def _summary(**fields: Any) -> Summary:
    base: dict[str, Any] = {
        "experiment": "sim",
        "at": AFTER_CUTOFF,
        "span": None,
        "runs": 3,
        "started": 0,
        "captured": None,
        "collected": (),
        "reused": 0,
        "ticks": (),
        "problems": (),
    }
    return Summary(**{**base, **fields})


def test_a_summary_with_nothing_in_it_says_so() -> None:
    assert render_summary(_summary()) == [
        "experiment sim, live, as of 2026-12-01T13:31:00Z",
        "runs: 3, 0 new",
        "nothing to do",
    ]


def test_a_summary_counts_each_state_a_tick_is_in() -> None:
    open_ = OPEN
    ticks = (
        _result("a", Outcome.FILLED, fills=2, rejections=1),
        _result("b", Outcome.FILLED, fills=0, error="the picker timed out"),
        _result("c", Outcome.UNFILLED, session_open=open_),
        _result("d", Outcome.SKIPPED),
        _result("e", Outcome.NO_PACKAGE),
    )
    summary = _summary(runs=5, ticks=ticks, span=Span(CUTOFF, AFTER_OPEN))
    assert render_summary(summary) == [
        "experiment sim, replay from 2026-12-01T13:30:00Z to 2026-12-01T14:46:00Z",
        "runs: 5, 0 new",
        "tick 2026-12-01T13:30:00Z: 5 runs, 2 filled, 1 decided, not yet filled,"
        " 1 skipped, past the decision window, 1 waiting for a package,"
        " fills at the open, 2026-12-01T14:30:00Z, 1 held after a picker error,"
        " 2 fills, 1 rejected orders",
    ]


def test_a_summary_lists_the_packages_it_saved() -> None:
    summary = _summary(collected=((CUTOFF, "sim-1a2b3c4d"),), reused=3)
    assert render_summary(summary)[2:] == [
        "packages: 1 collected, 3 reused",
        "  2026-12-01T13:30:00Z sim-1a2b3c4d",
    ]


def test_a_range_cannot_turn_a_live_run_into_a_replay_run(harness: Harness) -> None:
    live = harness.at(datetime.fromisoformat("2026-12-03T13:00:00+00:00")).run()
    assert live.code == 0
    result = harness.at(LATER).run("--from", "2026-12-03T13:00:00Z", "--to", "2026-12-04T13:30:00Z")
    assert result.code == 1
    assert "exists, and is not a replay run" in result.err[0]
    assert harness.sessions() == (0, 0, 0, 0)


def test_a_live_call_leaves_the_replay_runs_alone(harness: Harness) -> None:
    harness.at(LATER).run(*REPLAY)
    replayed = len(harness.runs())
    now = datetime.fromisoformat("2026-12-08T13:00:00+00:00")
    result = harness.at(now).run()
    assert result.out[1] == "runs: 3, 3 new"
    assert len(harness.runs()) == replayed + 3
    for run in harness.runs():
        events = harness.events(run)
        if events[0].data["replay"]:
            assert max(e.tick for e in events) == 3
