"""`sp` wired to a simulated experiment: its run and tick commands on a fake clock and
fixture bars."""

from __future__ import annotations

import io
from pathlib import Path

from stockpicker.cli import main
from stockpicker.cli.run import run_command
from stockpicker.cli.tick import tick_command
from stockpicker.data.capture import Pacing
from tests.stockpicker.data.fakes import FakeSource, FakeTime
from tests.stockpicker.runner.simulated import HISTORIES, START, write_experiment


class SimulatedSp:
    """`sp run` and `sp tick` against `<root>/experiments`, holding one simulated experiment."""

    def __init__(self, root: Path, experiment: bool = True):
        self.experiments = root / "experiments"
        if experiment:
            write_experiment(self.experiments)
        self.clock = FakeTime(START)
        pacing = Pacing(self.clock.now, self.clock.sleep)
        source = FakeSource(HISTORIES)
        self.commands = (run_command(pacing), tick_command(lambda _: source, pacing))

    def __call__(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        where = [] if argv[:2] == ("tick", "show") else ["--experiments", str(self.experiments)]
        status = main([*argv, *where], self.commands, out)
        return status, out.getvalue()
