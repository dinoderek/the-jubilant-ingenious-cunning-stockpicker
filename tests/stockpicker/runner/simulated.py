"""A simulated experiment for the runner and `sp` tests: fixture bars and a fake clock.

The experiment trades AAPL, MSFT and KO on the XNYS calendar, with the picker
and baselines it is given. Fixture bars close every XNYS session from 24
November to 8 December 2026 (27 November closes early), at prices that move
each session. Runs start at 20:35 UTC on 30 November, 25 minutes before that
session closes, so either cadence soon sees a new close. A `Simulation`
creates the experiment's runs and steps its clock a minute past each next due
tick, running `run_due` each time, as a cron job calling `sp tick` would.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.clock import Clock
from stockpicker.core.config import ExperimentConfig, load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Symbol
from stockpicker.data.capture import Pacing
from stockpicker.data.source import SymbolHistory
from stockpicker.ledger.events import TICK, Event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.runs import create_runs
from stockpicker.runner.tick import Inputs, Report, TickResult, run_due
from tests.stockpicker.data.fakes import FakeSource, FakeTime, bar, history

AAPL, MSFT, KO = Symbol("AAPL"), Symbol("MSFT"), Symbol("KO")
CLOSES = (
    datetime(2026, 11, 24, 21, tzinfo=UTC),
    datetime(2026, 11, 25, 21, tzinfo=UTC),
    datetime(2026, 11, 27, 18, tzinfo=UTC),
    *(
        datetime(2026, month, day, 21, tzinfo=UTC)
        for month, day in ((11, 30), (12, 1), (12, 2), (12, 3), (12, 4), (12, 7), (12, 8))
    ),
)
PRICES = {
    AAPL: ("9", "9.5", "9.8", "10", "11", "12", "11.5", "13", "12.5", "14"),
    MSFT: ("21", "20", "20.2", "20", "19", "21", "22", "20.5", "23", "24"),
    KO: ("29", "29.5", "30.1", "30", "31", "29.5", "30", "32", "31", "33"),
}
HISTORIES: dict[Symbol, SymbolHistory] = {
    symbol: history(*(bar(close, price) for close, price in zip(CLOSES, prices, strict=True)))
    for symbol, prices in PRICES.items()
}
START = datetime(2026, 11, 30, 20, 35, tzinfo=UTC)

SESSION = 'kind = "session"\nafter_close = "15m"\ndecision_window = "4h"'
INTERVAL = 'kind = "interval"\nevery = "5m"\ndecision_window = "4h"'
BASELINES = """
[baselines.index]
kind = "buy-and-hold-index"

[baselines.random]
kind = "random"
seed = 7
"""
NO_BASELINES = "\n[baselines]\n"


def write_experiment(
    root: Path,
    name: str = "sim",
    cadence: str = SESSION,
    picker: str = "equal-weight",
    baselines: str = BASELINES,
) -> Path:
    """An experiment directory under `root`; returns it."""
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "prompt.md").write_text("Pick well.\n", encoding="utf-8")
    (directory / "experiment.toml").write_text(
        f"""\
schema_version = 1
prompt = "prompt.md"
runs = 1

[universe]
calendar = "XNYS"
symbols = ["AAPL", "MSFT", "KO"]

[cadence]
{cadence}

[portfolio]
starting_cash = 100000
currency = "USD"
trade_cost_bps = 5
max_position_weight = 0.5
long_only = true
fractional_shares = true

[research]
dossier_max_age = "7d"

[picker]
kind = "{picker}"
model = "sonnet"
effort = "medium"
timeout = "20m"
retries = 2
{baselines}
[researcher]
model = "sonnet"
effort = "medium"
timeout = "15m"
retries = 1
concurrency = 4

[capture]
retries = 0
backoff = "0s"
lookback = "30d"
""",
        encoding="utf-8",
    )
    return directory


def _untimed(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: 0 if k == "duration_ms" else _untimed(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_untimed(item) for item in value]
    return value


def untimed(events: list[Event]) -> list[Event]:
    """The events with every session's `duration_ms` zeroed: the one value two
    simulations' fake sessions never share."""
    return [replace(e, data=_untimed(dict(e.data))) for e in events]


class Simulation:
    """An experiment's runs, created at `start`, ticked by a fake clock and fixture bars."""

    def __init__(self, data_root: Path, experiment: Path, start: datetime = START):
        self.experiment = experiment
        self.config: ExperimentConfig = load_experiment(experiment)
        self.data = DataDir(data_root).ensure()
        self.clock = FakeTime(start)
        self.source = FakeSource(HISTORIES)
        pacing = Pacing(self.clock.now, self.clock.sleep)
        experiments = {self.config.name: self.config}
        self.inputs = Inputs(self.data, experiments, lambda _: self.source, pacing)
        self.ledger = Ledger(self.data)
        self.runs = [plan.run for plan, _ in create_runs(self.data, self.config, start)]
        self.start = start

    def reload(self) -> None:
        """Loads the experiment's config again, as the next `sp tick` would."""
        self.config = load_experiment(self.experiment)
        self.inputs = replace(self.inputs, experiments={self.config.name: self.config})

    def run(self) -> list[TickResult]:
        """`sp tick` at the clock's current time, which every run must tick through."""
        report = self.report()
        assert report.failures == []
        return report.ticks

    def report(self) -> Report:
        """`sp tick` at the clock's current time, with any run that could not tick."""
        return run_due(self.inputs)

    def step(self) -> list[TickResult]:
        """Moves the clock a minute past the next due tick, then runs what is due."""
        self.clock.current = self.next_due() + timedelta(minutes=1)
        return self.run()

    def next_due(self) -> datetime:
        """When the first run's next tick is due."""
        ticks = [e for e in self.ledger.events(self.runs[0]) if e.kind == TICK]
        if ticks:
            return datetime.fromisoformat(str(ticks[-1].data["next_due"]))
        timing = self.config.timing
        calendar = TradingCalendar(self.config.universe.calendar, start=self.start)
        clock = Clock(calendar, timing.cadence, timing.decision_window, self.start)
        return clock.due(self.start + timedelta(days=4))[0].tick.as_of

    def events(self, run: str, tick: int | None = None) -> list[Event]:
        """A run's recorded events, or one tick's."""
        return self.ledger.events(run, tick=tick)

    def ledger_bytes(self) -> dict[str, bytes]:
        """Every ledger file's content, by name."""
        return {p.name: p.read_bytes() for p in sorted((self.data.root / "events").iterdir())}
