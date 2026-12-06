"""Experiment config: one self-contained directory per experiment.

`experiments/<name>/experiment.toml` holds every setting; the prompt it names is
a Markdown file beside it. The directory name is the experiment's name, so a
new experiment is a new directory and no code change. Loading is strict: a
missing, mistyped or unknown key raises `ConfigError`.

Runs: `runs` runs of the picker kind `[picker]` names, plus one run per
`[baselines.<name>]` table, each naming its own kind. A key such a table holds
beyond those the loader reads is the kind's own setting, which the kind reads.

Versions: `schema_version` is the config format; `fingerprint` identifies the
content (config and prompt bytes), so the ledger can record which config each
of a run's decisions used.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from stockpicker.core.calendar import calendar_names
from stockpicker.core.clock import Cadence, IntervalCadence, SessionCadence
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.core.types import Money, Symbol, parse_symbol

CONFIG_FILE = "experiment.toml"
SCHEMA_VERSION = 1
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PICKER = "picker"
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
PICKER_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")
"""A picker kind's name, as configs and the picker registry spell it."""


@dataclass(frozen=True)
class Universe:
    """The symbols an experiment trades, and the exchange calendar they follow."""

    calendar: str
    symbols: tuple[Symbol, ...]


@dataclass(frozen=True)
class Timing:
    """How often ticks happen, and how long after its due time a tick may still run."""

    cadence: Cadence
    decision_window: timedelta


@dataclass(frozen=True)
class CaptureSettings:
    """Market-data capture: how often a batch with missing symbols is retried, the wait
    before the first retry (doubling each time), and how far back a symbol's first
    capture reaches."""

    retries: int
    backoff: timedelta
    lookback: timedelta


@dataclass(frozen=True)
class Portfolio:
    """Starting cash, trading costs and constraints."""

    starting_cash: Money
    trade_cost_bps: Decimal
    max_position_weight: Decimal
    long_only: bool
    fractional_shares: bool


@dataclass(frozen=True)
class Agent:
    """A Claude session's model, effort, timeout and retries."""

    model: str
    effort: str
    timeout: timedelta
    retries: int


@dataclass(frozen=True)
class Researcher:
    """The researcher sessions: an agent, run `concurrency` at a time."""

    agent: Agent
    concurrency: int


@dataclass(frozen=True)
class RunSpec:
    """`count` runs of one picker kind. `name` is `picker` for the experiment's picker, else
    the baseline's table name; `settings` holds the kind's own keys from the `key` table."""

    name: str
    kind: str
    count: int
    baseline: bool
    settings: Mapping[str, Any]
    source: Path
    key: str

    def table(self) -> Table:
        """The kind's own settings, as a strict table that names where they came from."""
        return Table(dict(self.settings), self.source, self.key)


@dataclass(frozen=True)
class ExperimentConfig:
    """One experiment, fully loaded."""

    name: str
    schema_version: int
    fingerprint: str
    prompt_file: str
    prompt: str
    runs: int
    universe: Universe
    timing: Timing
    capture: CaptureSettings
    portfolio: Portfolio
    dossier_max_age: timedelta
    picker: Agent
    researcher: Researcher
    run_specs: tuple[RunSpec, ...]
    """The experiment's picker first, then each baseline in file order."""


def load_experiment(directory: Path) -> ExperimentConfig:
    """Loads `directory/experiment.toml` and its prompt; the directory name is the name."""
    source = directory / CONFIG_FILE
    if not source.is_file():
        raise ConfigError(f"{source}: missing; an experiment directory needs {CONFIG_FILE}")
    raw = source.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{source}: not valid TOML: {error}") from error
    top = Table(data, source)
    version = top.integer("schema_version", 1)
    if version != SCHEMA_VERSION:
        raise top.fail("schema_version", f"expected {SCHEMA_VERSION}, got {version}")
    prompt_file = top.text("prompt")
    prompt_bytes = _read_prompt(top, directory, prompt_file)
    runs = top.integer("runs", 1)
    picker, picker_spec = _picker(top.table(PICKER), runs)
    config = ExperimentConfig(
        name=directory.name,
        schema_version=version,
        fingerprint=hashlib.sha256(raw + b"\0" + prompt_bytes).hexdigest(),
        prompt_file=prompt_file,
        prompt=prompt_bytes.decode("utf-8"),
        runs=runs,
        universe=_universe(top.table("universe")),
        timing=_timing(top.table("cadence")),
        capture=read_capture(top.table("capture")),
        portfolio=_portfolio(top.table("portfolio")),
        dossier_max_age=_dossier_max_age(top.table("research")),
        picker=picker,
        researcher=_researcher(top.table("researcher")),
        run_specs=(picker_spec, *_baselines(top.table("baselines"))),
    )
    top.done()
    return config


def load_experiments(root: Path) -> dict[str, ExperimentConfig]:
    """Loads every experiment directory under `root`, by name; files directly in it are ignored."""
    if not root.is_dir():
        raise ConfigError(f"{root}: not a directory")
    directories = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    return {d.name: load_experiment(d) for d in directories}


def _read_prompt(top: Table, directory: Path, name: str) -> bytes:
    if Path(name).name != name or not name.endswith(".md"):
        raise top.fail("prompt", f"expected a Markdown file name beside the config, got {name!r}")
    path = directory / name
    if not path.is_file():
        raise top.fail("prompt", f"{name} does not exist in {directory}")
    content = path.read_bytes()
    if not content.strip():
        raise top.fail("prompt", f"{name} is empty")
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise top.fail("prompt", f"{name} is not UTF-8 text") from error
    return content


def _universe(table: Table) -> Universe:
    calendar = table.text("calendar")
    if calendar not in calendar_names():
        raise table.fail("calendar", f"unknown exchange calendar {calendar!r}")
    names = table.strings("symbols")
    try:
        symbols = tuple(parse_symbol(name) for name in names)
    except ValueError as error:
        raise table.fail("symbols", str(error)) from error
    if len(set(symbols)) != len(symbols):
        raise table.fail("symbols", "symbols must be unique")
    table.done()
    return Universe(calendar=calendar, symbols=symbols)


def _timing(table: Table) -> Timing:
    kind = table.choice("kind", ("session", "interval"))
    key = "after_close" if kind == "session" else "every"
    span = table.duration(key)
    try:
        cadence: Cadence = SessionCadence(span) if kind == "session" else IntervalCadence(span)
    except ValueError as error:
        raise table.fail(key, str(error)) from error
    window = table.duration("decision_window")
    if window <= timedelta(0):
        raise table.fail("decision_window", "must be positive")
    table.done()
    return Timing(cadence=cadence, decision_window=window)


def read_capture(table: Table) -> CaptureSettings:
    """A whole `[capture]` table."""
    backoff = table.duration("backoff")
    lookback = table.duration("lookback")
    if lookback <= timedelta(0):
        raise table.fail("lookback", "must be positive")
    capture = CaptureSettings(
        retries=table.integer("retries", 0), backoff=backoff, lookback=lookback
    )
    table.done()
    return capture


def _portfolio(table: Table) -> Portfolio:
    cash = table.number("starting_cash")
    if cash <= 0:
        raise table.fail("starting_cash", f"must be positive, got {cash}")
    currency = table.text("currency")
    cost = table.number("trade_cost_bps")
    if cost < 0:
        raise table.fail("trade_cost_bps", f"cannot be negative, got {cost}")
    cap = table.number("max_position_weight")
    if not 0 < cap <= 1:
        raise table.fail("max_position_weight", f"must be above 0 and at most 1, got {cap}")
    try:
        money = Money(cash, currency)  # the amount is already checked: only the currency fails
    except ValueError as error:
        raise table.fail("currency", str(error)) from error
    portfolio = Portfolio(
        starting_cash=money,
        trade_cost_bps=cost,
        max_position_weight=cap,
        long_only=table.boolean("long_only"),
        fractional_shares=table.boolean("fractional_shares"),
    )
    table.done()
    return portfolio


def _dossier_max_age(table: Table) -> timedelta:
    age = table.duration("dossier_max_age")
    if age <= timedelta(0):
        raise table.fail("dossier_max_age", "must be positive")
    table.done()
    return age


def _picker(table: Table, runs: int) -> tuple[Agent, RunSpec]:
    kind = _kind(table)
    agent = read_agent(table)
    spec = RunSpec(PICKER, kind, runs, False, table.rest(), table.source, PICKER)
    return agent, spec


def _baselines(table: Table) -> list[RunSpec]:
    specs: list[RunSpec] = []
    for name in table.rest():
        if not _NAME.fullmatch(name) or name == PICKER:
            raise table.fail(
                name,
                f"a baseline name is lower-case letters, digits and -, starting with a"
                f" letter, never {PICKER}",
            )
        baseline = table.table(name)
        kind = _kind(baseline)
        specs.append(RunSpec(name, kind, 1, True, baseline.rest(), table.source, baseline.path))
    return specs


def _kind(table: Table) -> str:
    kind = table.text("kind")
    if not PICKER_KIND.fullmatch(kind):
        raise table.fail("kind", f"a picker kind is lower-case letters, digits and -, got {kind!r}")
    return kind


def read_agent(table: Table) -> Agent:
    """A session's `model`, `effort`, `timeout` and `retries` keys; other keys are left unread."""
    timeout = table.duration("timeout")
    if timeout <= timedelta(0):
        raise table.fail("timeout", "must be positive")
    return Agent(
        model=table.text("model"),
        effort=table.choice("effort", EFFORTS),
        timeout=timeout,
        retries=table.integer("retries", 0),
    )


def _researcher(table: Table) -> Researcher:
    agent = read_agent(table)
    researcher = Researcher(agent=agent, concurrency=table.integer("concurrency", 1))
    table.done()
    return researcher
