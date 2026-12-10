"""Universe definitions: one directory per universe under `universes/` in the repo.

`universes/<name>/universe.toml` holds the settings and `members.toml` beside it
the membership (`stockpicker.universe.membership`). The directory name is the
universe's name, and the readable part of its IDs. Loading is strict: a
missing, mistyped or unknown key raises `ConfigError` naming the key.

The settings: the exchange `calendar`; the `[cadence]`, one tick per session a
duration before its open, with its decision window; `[capture]` for market
data; the `collection_window`, how far back a past instant may be collected;
and `[research]`, a session's settings per research product and for the
reviewer, how many sessions run at once, the allowed source kinds, and how
many ticks of feeds a research set serves. Each research product's session
also sets its budget (`Budget`): `max_searches` and `max_fetches`, the web
searches and fetches its prompt allows, and `max_turns`, the turn limit its
launch sets; each a required whole number of at least 1. The reviewer has none.
It may set `sample_one_in` instead, a whole number of at least 1, by default
`SAMPLE_ONE_IN`: one item in so many that it could judge on recorded or verified
evidence has its page fetched anyway (`stockpicker.research.sample`).
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from stockpicker.core.calendar import calendar_names
from stockpicker.core.clock import BeforeOpenCadence
from stockpicker.core.config import (
    CLAUDE,
    CODEX,
    Agent,
    CaptureSettings,
    Timing,
    read_agent,
    read_capture,
)
from stockpicker.core.ids import NAME, digest
from stockpicker.core.timeutil import format_duration
from stockpicker.core.tomltable import ConfigError, Table
from stockpicker.universe.membership import MEMBERS_FILE, Membership, load_membership

SETTINGS_FILE = "universe.toml"
SCHEMA_VERSION = 1
PRODUCTS = ("market_feed", "ticker_feed", "company_file", "reviewer")
"""The research sessions a universe configures: three research products and the reviewer."""
BUDGETED = PRODUCTS[:3]
"""The research sessions that set a budget: the three products, not the reviewer."""
SAMPLE_ONE_IN = 5
"""The reviewer's `sample_one_in` when its settings leave it out."""
SOURCE_KINDS = ("filing", "company", "news")
"""Company filings; company press releases and investor pages; dated news articles."""


@dataclass(frozen=True)
class Budget:
    """A research product's session budget: the web searches and fetches its prompt
    allows, and the turn limit its launch sets."""

    searches: int
    fetches: int
    turns: int

    def to_data(self) -> dict[str, int]:
        """As settings data, by the keys it is configured with."""
        return {"max_searches": self.searches, "max_fetches": self.fetches, "max_turns": self.turns}


@dataclass(frozen=True)
class ResearchSettings:
    """How a universe's research is produced and reviewed."""

    agents: Mapping[str, Agent]
    """One session setting per name in `PRODUCTS`."""
    concurrency: int
    sources: tuple[str, ...]
    feed_lookback: int
    budgets: Mapping[str, Budget]
    """One budget per name in `BUDGETED`."""
    sample_one_in: int = SAMPLE_ONE_IN
    """One item in so many with recorded or verified evidence is fetched anyway."""

    def to_data(self) -> dict[str, Any]:
        """The settings that shape research output, as plain data with durations as text.

        `concurrency` is left out: how many sessions run at once changes no output.
        """
        return {
            "agents": {
                name: {
                    **agent.model_settings(),
                    "timeout": format_duration(agent.timeout),
                    "retries": agent.retries,
                }
                for name, agent in self.agents.items()
            },
            "budgets": {name: budget.to_data() for name, budget in self.budgets.items()},
            "sources": list(self.sources),
            "feed_lookback": self.feed_lookback,
            "sample_one_in": self.sample_one_in,
        }

    def digest(self) -> str:
        """A digest of the settings: equal settings, equal digest."""
        return digest(self.to_data())


@dataclass(frozen=True)
class UniverseDefinition:
    """One universe, fully loaded."""

    name: str
    calendar: str
    timing: Timing
    capture: CaptureSettings
    collection_window: timedelta
    research: ResearchSettings
    membership: Membership


def load_universe(directory: Path) -> UniverseDefinition:
    """Loads `directory/universe.toml` and `directory/members.toml`; the directory is the name."""
    if not NAME.fullmatch(directory.name):
        raise ConfigError(
            f"{directory}: a universe name is lower-case letters, digits and -, starting"
            " with a letter"
        )
    source = directory / SETTINGS_FILE
    if not source.is_file():
        raise ConfigError(f"{source}: missing; a universe directory needs {SETTINGS_FILE}")
    try:
        data = tomllib.loads(source.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{source}: not valid TOML: {error}") from error
    top = Table(data, source)
    version = top.integer("schema_version", 1)
    if version != SCHEMA_VERSION:
        raise top.fail("schema_version", f"expected {SCHEMA_VERSION}, got {version}")
    calendar = top.text("calendar")
    if calendar not in calendar_names():
        raise top.fail("calendar", f"unknown exchange calendar {calendar!r}")
    window = top.duration("collection_window")
    if window <= timedelta(0):
        raise top.fail("collection_window", "must be positive")
    definition = UniverseDefinition(
        name=directory.name,
        calendar=calendar,
        timing=_timing(top.table("cadence")),
        capture=read_capture(top.table("capture")),
        collection_window=window,
        research=_research(top.table("research")),
        membership=load_membership(directory / MEMBERS_FILE),
    )
    top.done()
    return definition


def load_universes(root: Path) -> dict[str, UniverseDefinition]:
    """Loads every universe directory under `root`, by name; files directly in it are ignored."""
    if not root.is_dir():
        raise ConfigError(f"{root}: not a directory")
    directories = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    return {d.name: load_universe(d) for d in directories}


def _timing(table: Table) -> Timing:
    lead = table.duration("before_open")
    try:
        cadence = BeforeOpenCadence(lead)
    except ValueError as error:
        raise table.fail("before_open", str(error)) from error
    window = table.duration("decision_window")
    if window <= timedelta(0):
        raise table.fail("decision_window", "must be positive")
    table.done()
    return Timing(cadence=cadence, decision_window=window)


def _research(table: Table) -> ResearchSettings:
    agents: dict[str, Agent] = {}
    budgets: dict[str, Budget] = {}
    sample = SAMPLE_ONE_IN
    for name in PRODUCTS:
        session = table.table(name)
        agents[name] = read_agent(session, backends=(CLAUDE, CODEX))
        if name in BUDGETED:
            budgets[name] = _budget(session)
        elif "sample_one_in" in session:
            sample = session.integer("sample_one_in", 1)
        session.done()
    sources = table.strings("sources")
    unknown = [kind for kind in sources if kind not in SOURCE_KINDS]
    if unknown:
        raise table.fail(
            "sources", f"expected kinds from {', '.join(SOURCE_KINDS)}, got {unknown[0]!r}"
        )
    if len(set(sources)) != len(sources):
        raise table.fail("sources", "source kinds must be unique")
    research = ResearchSettings(
        agents=agents,
        concurrency=table.integer("concurrency", 1),
        sources=sources,
        feed_lookback=table.integer("feed_lookback", 1),
        budgets=budgets,
        sample_one_in=sample,
    )
    table.done()
    return research


def _budget(table: Table) -> Budget:
    return Budget(
        searches=table.integer("max_searches", 1),
        fetches=table.integer("max_fetches", 1),
        turns=table.integer("max_turns", 1),
    )
