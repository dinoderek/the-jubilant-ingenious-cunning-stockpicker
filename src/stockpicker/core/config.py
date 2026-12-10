"""Experiment config: one self-contained directory per experiment.

`experiments/<name>/experiment.toml` names the universe the experiment runs on,
its portfolio rules, its picker configurations and its baselines; each picker
configuration's prompt is a Markdown file beside it. The directory name is the
experiment's name, so a new experiment is a new directory and no code change.
Loading is strict: a missing, mistyped or unknown key raises `ConfigError`.

    schema_version = 2
    universe = "<name>"              a directory under `universes/`
    [portfolio]                      the rules every run of the experiment trades under
    [pickers.<name>]                 a model-backed picker: backend (optional), prompt,
                                     model, effort, timeout, retries and repeats
    [baselines.<name>]               a baseline: its picker `kind`, and any key the kind
                                     reads as its own setting; one run

Picker configurations and baselines share one namespace of names. Each has a
content ID (`PickerConfig.id`, `stockpicker.core.ids`): a model-backed picker's from its
backend, prompt, model and effort, a baseline's from its kind and settings, both with the
portfolio rules. An edit makes a new configuration, and so new runs; timeout,
retries and repeats change no decision, so they are not part of it.

The universe, cadence, capture and research settings are the universe's
(`stockpicker.universe.definition`); `Agent`, `CaptureSettings` and `Timing` are
shared with it.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from stockpicker.core.clock import BeforeOpenCadence
from stockpicker.core.ids import HASH_LENGTH, content_id, digest
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.core.types import Money

CONFIG_FILE = "experiment.toml"
SCHEMA_VERSION = 2
EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE = "claude"
CODEX = "codex"
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
MAX_REPEATS = 100
"""At most this many runs of one picker configuration, so every run ID stays short."""
PICKER_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")
"""A picker kind's name, as configs and the picker registry spell it."""


@dataclass(frozen=True)
class Timing:
    """When ticks happen, and how long after its instant a tick may still be decided."""

    cadence: BeforeOpenCadence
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

    def to_data(self) -> dict[str, Any]:
        """The rules as plain data, numbers as text."""
        return {
            "starting_cash": str(self.starting_cash.amount),
            "currency": self.starting_cash.currency,
            "trade_cost_bps": str(self.trade_cost_bps),
            "max_position_weight": str(self.max_position_weight),
            "long_only": self.long_only,
            "fractional_shares": self.fractional_shares,
        }


@dataclass(frozen=True)
class Agent:
    """A session's backend, model, effort, timeout and retries."""

    model: str
    effort: str
    timeout: timedelta
    retries: int
    backend: str = CLAUDE

    def model_settings(self) -> dict[str, str]:
        """Model selection as key data, omitting the default provider for stable keys."""
        settings = {"model": self.model, "effort": self.effort}
        if self.backend != CLAUDE:
            settings["provider"] = self.backend
        return settings


@dataclass(frozen=True)
class PickerConfig:
    """One picker configuration: a model-backed picker (`agent` and `prompt` set) or a baseline
    (`baseline`, its kind's own keys in `settings`), run `repeats` times, and its ID."""

    name: str
    kind: str
    baseline: bool
    repeats: int
    agent: Agent | None
    prompt: str
    settings: Mapping[str, Any]
    id: str
    source: Path
    key: str

    def table(self) -> Table:
        """The kind's own settings, as a strict table that names where they came from."""
        return Table(dict(self.settings), self.source, self.key)

    def describe(self) -> dict[str, Any]:
        """The settings that shape its decisions, as plain data for the ledger: a model-backed
        picker's model, effort and a short digest of its prompt, a baseline's own."""
        if self.agent is None:
            return dict(self.settings)
        prompt = digest(self.prompt.encode("utf-8"))[:HASH_LENGTH]
        return {"model": self.agent.model, "effort": self.agent.effort, "prompt": prompt}


@dataclass(frozen=True)
class ExperimentConfig:
    """One experiment, fully loaded."""

    name: str
    schema_version: int
    universe: str
    portfolio: Portfolio
    pickers: tuple[PickerConfig, ...]
    """The picker configurations in file order, then each baseline in file order."""


def load_experiment(directory: Path) -> ExperimentConfig:
    """Loads `directory/experiment.toml` and its prompts; the directory name is the name."""
    source = directory / CONFIG_FILE
    if not source.is_file():
        raise ConfigError(f"{source}: missing; an experiment directory needs {CONFIG_FILE}")
    try:
        data = tomllib.loads(source.read_bytes().decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{source}: not valid TOML: {error}") from error
    top = Table(data, source)
    version = top.integer("schema_version", 1)
    if version != SCHEMA_VERSION:
        raise top.fail("schema_version", f"expected {SCHEMA_VERSION}, got {version}")
    universe = top.text("universe")
    if not _NAME.fullmatch(universe):
        raise top.fail("universe", f"not a universe name: {universe!r}")
    portfolio = _portfolio(top.table("portfolio"))
    pickers = _pickers(top.table("pickers"), directory, portfolio)
    baselines = _baselines(top.table("baselines"), portfolio, {p.name for p in pickers})
    if not pickers and not baselines:
        raise top.fail("pickers", "an experiment needs a picker configuration or a baseline")
    config = ExperimentConfig(
        name=directory.name,
        schema_version=version,
        universe=universe,
        portfolio=portfolio,
        pickers=(*pickers, *baselines),
    )
    top.done()
    return config


def load_experiments(root: Path) -> dict[str, ExperimentConfig]:
    """Loads every experiment directory under `root`, by name; files directly in it are ignored."""
    if not root.is_dir():
        raise ConfigError(f"{root}: not a directory")
    directories = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    return {d.name: load_experiment(d) for d in directories}


def _read_prompt(table: Table, directory: Path) -> str:
    name = table.text("prompt")
    if Path(name).name != name or not name.endswith(".md"):
        raise table.fail("prompt", f"expected a Markdown file name beside the config, got {name!r}")
    path = directory / name
    if not path.is_file():
        raise table.fail("prompt", f"{name} does not exist in {directory}")
    content = path.read_bytes()
    if not content.strip():
        raise table.fail("prompt", f"{name} is empty")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise table.fail("prompt", f"{name} is not UTF-8 text") from error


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


def _named(table: Table, taken: set[str]) -> list[str]:
    names = list(table.rest())
    for name in names:
        if not _NAME.fullmatch(name):
            raise table.fail(
                name,
                "a picker configuration or baseline name is lower-case letters, digits"
                " and -, starting with a letter",
            )
        if name in taken:
            raise table.fail(name, f"{name!r} names a picker configuration already")
    return names


def _pickers(table: Table, directory: Path, portfolio: Portfolio) -> list[PickerConfig]:
    pickers: list[PickerConfig] = []
    for name in _named(table, set()):
        entry = table.table(name)
        prompt = _read_prompt(entry, directory)
        agent = read_agent(entry, backends=(CLAUDE, CODEX))
        repeats = entry.integer("repeats", 1)
        if repeats > MAX_REPEATS:
            raise entry.fail("repeats", f"must be at most {MAX_REPEATS}, got {repeats}")
        entry.done()
        content = {
            "kind": agent.backend,
            "prompt": prompt,
            "model": agent.model,
            "effort": agent.effort,
            "portfolio": portfolio.to_data(),
        }
        pickers.append(
            PickerConfig(
                name=name,
                kind=agent.backend,
                baseline=False,
                repeats=repeats,
                agent=agent,
                prompt=prompt,
                settings={},
                id=content_id(name, content),
                source=table.source,
                key=entry.path,
            )
        )
    return pickers


def _baselines(table: Table, portfolio: Portfolio, taken: set[str]) -> list[PickerConfig]:
    baselines: list[PickerConfig] = []
    for name in _named(table, taken):
        entry = table.table(name)
        kind = _kind(entry)
        settings = entry.rest()
        content = {"kind": kind, "settings": settings, "portfolio": portfolio.to_data()}
        try:
            picker_id = content_id(name, content)
        except (TypeError, ValueError) as error:
            raise entry.fail("kind", f"its settings must be plain TOML values: {error}") from error
        baselines.append(
            PickerConfig(
                name=name,
                kind=kind,
                baseline=True,
                repeats=1,
                agent=None,
                prompt="",
                settings=settings,
                id=picker_id,
                source=table.source,
                key=entry.path,
            )
        )
    return baselines


def _kind(table: Table) -> str:
    kind = table.text("kind")
    if not PICKER_KIND.fullmatch(kind):
        raise table.fail("kind", f"a picker kind is lower-case letters, digits and -, got {kind!r}")
    return kind


def read_agent(table: Table, *, backends: tuple[str, ...] = ()) -> Agent:
    """Read session settings, consuming an optional `backend` when choices are supplied."""
    timeout = table.duration("timeout")
    if timeout <= timedelta(0):
        raise table.fail("timeout", "must be positive")
    return Agent(
        model=table.text("model"),
        effort=table.choice("effort", EFFORTS),
        timeout=timeout,
        retries=table.integer("retries", 0),
        backend=table.choice("backend", backends) if backends and "backend" in table else CLAUDE,
    )
