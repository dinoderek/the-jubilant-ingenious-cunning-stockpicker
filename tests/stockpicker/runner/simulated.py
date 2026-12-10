"""A simulated experiment for the runner and `sp` tests: a universe on fixture bars and
opening prices, the collector over them with the fake `claude` researching, and a fake
clock.

The universe `sim` holds AAPL, MSFT and KO on the XNYS calendar, with a tick at 13:30
UTC, an hour before each session's 14:30 open, and a one-hour decision window. Fixture
bars close every XNYS session from 24 November to 8 December 2026 (27 November closes
early), at prices that move each session, and each session opens a quarter below its
close. Runs start at `START`, the evening of 30 November, so their first tick is
1 December's.

A `Simulation` plays what a scheduler calling the collector and the runner would:
`step` plays the next live tick (`live`): it captures the bars closed so far just
before the cutoff, collects the package and runs the runner at the cutoff, which
decides, then collects the fill prices once the open has settled and runs the runner
again, which fills. `collect` collects a past package and its fill prices in one pass,
for replay runs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from stockpicker.collector.collect import Collected, Collector
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.config import ExperimentConfig, load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Symbol
from stockpicker.data.capture import Pacing
from stockpicker.data.fills import SETTLE
from stockpicker.data.source import SymbolHistory
from stockpicker.data.store import MarketStore
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from stockpicker.runner.runs import create_runs
from stockpicker.runner.tick import Inputs, Report, TickResult, run_due
from stockpicker.universe.definition import UniverseDefinition, load_universe
from tests.conftest import write
from tests.stockpicker.data.fakes import (
    FakeMarket,
    FakeOpens,
    FakeSource,
    FakeTime,
    bar,
    history,
)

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
QUARTER = Decimal("0.25")
OPENS = {
    close.replace(hour=14, minute=30): {
        symbol: Decimal(prices[n]) - QUARTER for symbol, prices in PRICES.items()
    }
    for n, close in enumerate(CLOSES)
}
"""Each session's opening prices, by its open: a quarter below its close."""
TICKS = tuple(datetime(2026, 12, day, 13, 30, tzinfo=UTC) for day in (1, 2, 3, 4, 7, 8))
"""The ticks the fixture serves, oldest first."""
START = datetime(2026, 11, 30, 20, tzinfo=UTC)
HOUR = timedelta(hours=1)

MEMBERS = ("AAPL", "MSFT", "KO")
AGENT = 'model = "sonnet"\neffort = "medium"\ntimeout = "15m"\nretries = 1'
BUDGET = "max_searches = 6\nmax_fetches = 6\nmax_turns = 25"
PICKER = """
[pickers.lean]
prompt = "prompt.md"
model = "sonnet"
effort = "medium"
timeout = "20m"
retries = 2
repeats = 1
"""
NO_PICKERS = "\n[pickers]\n"
CODEX_PICKER = """
[pickers.codex]
backend = "codex"
prompt = "prompt.md"
model = "gpt-6-luna"
effort = "low"
timeout = "65s"
retries = 2
repeats = 1
"""
BASELINES = """
[baselines.index]
kind = "buy-and-hold-index"

[baselines.random]
kind = "random"
seed = 7
"""
NO_BASELINES = "\n[baselines]\n"


def write_universe(root: Path, name: str = "sim", members: dict[str, str] | None = None) -> Path:
    """A universe directory under `root` of `members`, each symbol with its `left`
    instant or "" (by default the three fixture symbols, none left); returns it."""
    rows = "".join(
        f'  {{ symbol = "{symbol}", joined = "2026-10-01T00:00:00Z"'
        + (f', left = "{left}"' if left else "")
        + " },\n"
        for symbol, left in (members or dict.fromkeys(MEMBERS, "")).items()
    )
    research = "".join(
        f"\n[research.{product}]\n{AGENT}\n{BUDGET}\n"
        for product in ("market_feed", "ticker_feed", "company_file")
    )
    research += f"\n[research.reviewer]\n{AGENT}\n"
    settings = f"""\
schema_version = 1
calendar = "XNYS"
collection_window = "30d"

[cadence]
before_open = "1h"
decision_window = "1h"

[capture]
retries = 0
backoff = "0s"
lookback = "30d"

[research]
concurrency = 4
sources = ["filing", "company", "news"]
feed_lookback = 1
{research}"""
    members_file = f'valid_from = "2026-10-01T00:00:00Z"\nmembers = [\n{rows}]\n'
    return write(root / name, {"universe.toml": settings, "members.toml": members_file})


def write_experiment(
    root: Path,
    name: str = "sim",
    universe: str = "sim",
    pickers: str = PICKER,
    baselines: str = BASELINES,
) -> Path:
    """An experiment directory under `root`; returns it."""
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "prompt.md").write_text("Pick well.\n", encoding="utf-8")
    (directory / "experiment.toml").write_text(
        f"""\
schema_version = 2
universe = "{universe}"

[portfolio]
starting_cash = 100000
currency = "USD"
trade_cost_bps = 5
max_position_weight = 0.5
long_only = true
fractional_shares = true
{pickers}{baselines}""",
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
    """An experiment on the `sim` universe, its packages collected and its runs ticked on a
    fake clock. With `start`, its runs are created from there, as live runs."""

    def __init__(
        self,
        root: Path,
        data_root: Path,
        experiment: Path | None = None,
        universe: Path | None = None,
        start: datetime | None = START,
    ):
        self.experiment = experiment or write_experiment(root / "experiments")
        self.universe_dir = universe or write_universe(root / "universes")
        self.config: ExperimentConfig = load_experiment(self.experiment)
        self.universe: UniverseDefinition = load_universe(self.universe_dir)
        self.data = DataDir(data_root).ensure()
        self.clock = FakeTime(START if start is None else start)
        self.market = FakeMarket(FakeSource(HISTORIES), FakeOpens(OPENS))
        self.ledger = Ledger(self.data)
        self.runs: list[str] = []
        self.played = 0
        if start is not None:
            self.create(start)

    @property
    def inputs(self) -> Inputs:
        """What the runner reads now."""
        experiments = {self.config.name: self.config}
        return Inputs(self.data, experiments, {self.universe.name: self.universe}, self.clock.now)

    def create(self, start: datetime, replay: bool = False) -> list[str]:
        """Creates the experiment's runs from `start`; returns their IDs."""
        created = create_runs(self.data, self.config, self.universe, start, replay)
        runs = [plan.run for plan, _ in created]
        self.runs += [run for run in runs if run not in self.runs]
        return runs

    def reload(self) -> None:
        """Loads the experiment's config again, as the next runner call would."""
        self.config = load_experiment(self.experiment)

    def collector(self) -> Collector:
        """The universe's collector on the fixture market and the fake clock."""

        def opened(calendar: TradingCalendar) -> FakeMarket:
            return self.market

        pacing = Pacing(self.clock.now, self.clock.sleep)
        return Collector(self.data, self.universe, opened, pacing)

    def capture(self, at: datetime) -> None:
        """Stores every fixture bar closed by `at`, fetched then."""
        closed = {
            symbol: history(*(b for b in found.bars if b.event_time <= at))
            for symbol, found in HISTORIES.items()
        }
        MarketStore(self.data).write(closed, at, "fake")

    def collect(self, instant: datetime) -> Collected:
        """Collects the package at a past instant, with its fill prices, by the clock."""
        return self.collector().collect(instant)

    def report(self) -> Report:
        """The runner at the clock's current time, with any run that could not tick."""
        return run_due(self.inputs)

    def run(self) -> list[TickResult]:
        """The runner at the clock's current time, which every run must tick through."""
        report = self.report()
        assert report.failures == []
        return report.ticks

    def decide(self, instant: datetime) -> list[TickResult]:
        """Captures the bars closed by just before the cutoff, collects the package just
        after it, and runs the runner then."""
        self.clock.current = instant - timedelta(minutes=30)
        self.capture(self.clock.current)
        self.clock.current = instant + timedelta(minutes=1)
        self.collect(instant)
        return self.run()

    def fill(self, instant: datetime) -> list[TickResult]:
        """Collects the fill prices once the open after the cutoff has settled, and runs the
        runner then."""
        self.clock.current = instant + HOUR + SETTLE + timedelta(minutes=1)
        self.collector().fills(instant)
        return self.run()

    def live(self, instant: datetime) -> tuple[list[TickResult], list[TickResult]]:
        """Plays a live tick: the runner's results at the cutoff, then after the open."""
        return self.decide(instant), self.fill(instant)

    def step(self) -> list[TickResult]:
        """Plays the next fixture tick live; the runner's results after the open."""
        _, filled = self.live(TICKS[self.played])
        self.played += 1
        return filled

    def events(self, run: str, tick: int | None = None) -> list[Event]:
        """A run's recorded events, or one tick's."""
        return self.ledger.events(run, tick=tick)

    def ledger_bytes(self) -> dict[str, bytes]:
        """Every ledger file's content, by name."""
        return {p.name: p.read_bytes() for p in sorted((self.data.root / "events").iterdir())}
