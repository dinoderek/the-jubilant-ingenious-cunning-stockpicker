"""`sp run` and the other `sp` commands on the simulated `sim` experiment and universe
(`tests.stockpicker.runner.simulated`), wired to a fake market, the fake `claude` and a
fake clock, for the `sp run` and acceptance tests."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.app import COMMANDS
from stockpicker.cli.command import Command
from stockpicker.cli.run import run_command
from stockpicker.core.datadir import DataDir
from stockpicker.data.capture import Pacing
from stockpicker.data.fills import SETTLE
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.tick import TICK_LOCK
from tests.stockpicker.data.fakes import FakeMarket, FakeOpens, FakeSource, FakeTime
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, Settings, install
from tests.stockpicker.runner.simulated import (
    BASELINES,
    HISTORIES,
    HOUR,
    OPENS,
    PICKER,
    TICKS,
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


@dataclass(frozen=True)
class Setup:
    """What a harness's experiment, universe, market and fake `claude` are: the
    experiment's picker and baseline tables, the universe's members (`write_universe`),
    the fake market (by default the fixture's), and the fake `claude`'s picker plan,
    researcher plan and settings (`install`)."""

    pickers: str = PICKER
    baselines: str = BASELINES
    members: dict[str, str] | None = None
    market: FakeMarket | None = None
    plan: str = "ok"
    research: str = ""
    settings: Settings = field(default_factory=Settings)


class Harness:
    """`sp run` on the `sim` experiment and universe, wired to a fake market and clock; the
    other `sp` commands on the same data directory."""

    def __init__(
        self,
        tmp_path: Path,
        data: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        setup: Setup | None = None,
    ):
        setup = setup or Setup()
        self.root = tmp_path
        self.data = data
        self.capsys = capsys
        self.experiment = write_experiment(
            tmp_path / "experiments", pickers=setup.pickers, baselines=setup.baselines
        )
        self.universe = write_universe(tmp_path / "universes", members=setup.members)
        self.clock = FakeTime(BEFORE_CUTOFF)
        self.market = setup.market or FakeMarket(FakeSource(HISTORIES), FakeOpens(OPENS))
        (tmp_path / "claude").mkdir()
        self.claude: FakeClaude = install(
            tmp_path / "claude", monkeypatch, setup.plan, setup.research, setup.settings
        )

    def at(self, now: datetime) -> Harness:
        self.clock.current = now
        return self

    def run(self, *args: str, experiment: str = "sim") -> Result:
        pacing = Pacing(self.clock.now, self.clock.sleep)
        command = run_command(lambda calendar: self.market, pacing)
        argv = [
            "run",
            experiment,
            "--experiments",
            str(self.root / "experiments"),
            "--universes",
            str(self.root / "universes"),
            *args,
        ]
        return self._main(argv, (command,))

    def sp(self, *argv: str) -> Result:
        """Any `sp` command but `sp run`, which reads only the data directory."""
        return self._main(list(argv))

    def _main(self, argv: list[str], commands: tuple[Command, ...] = COMMANDS) -> Result:
        out = io.StringIO()
        self.capsys.readouterr()
        code = main(argv, commands=commands, out=out)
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
