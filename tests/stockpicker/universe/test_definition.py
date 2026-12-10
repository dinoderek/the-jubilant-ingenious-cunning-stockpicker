import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.core.clock import BeforeOpenCadence
from stockpicker.core.config import Agent, CaptureSettings
from stockpicker.core.tomltable import ConfigError
from stockpicker.universe.definition import (
    BUDGETED,
    PRODUCTS,
    SAMPLE_ONE_IN,
    SETTINGS_FILE,
    Budget,
    load_universe,
    load_universes,
)
from stockpicker.universe.membership import MEMBERS_FILE

REPO = Path(__file__).resolve().parents[3]
STARTER = REPO / "universes" / "starter"


def copy_starter(root: Path, name: str = "starter") -> Path:
    shutil.copytree(STARTER, root / name)
    return root / name


def edit(directory: Path, old: str, new: str) -> None:
    path = directory / SETTINGS_FILE
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_a_valid_directory_loads_with_its_settings(tmp_path: Path) -> None:
    universe = load_universe(copy_starter(tmp_path, "mine"))
    assert universe.name == "mine"
    assert universe.calendar == "XNYS"
    assert universe.timing.cadence == BeforeOpenCadence(timedelta(hours=1))
    assert universe.timing.decision_window == timedelta(hours=1)
    assert universe.capture == CaptureSettings(2, timedelta(seconds=30), timedelta(days=30))
    assert universe.collection_window == timedelta(days=30)
    research = universe.research
    assert list(research.agents) == list(PRODUCTS)
    assert research.agents["company_file"] == Agent("sonnet", "high", timedelta(minutes=30), 1)
    assert research.sources == ("filing", "company", "news")
    assert (research.concurrency, research.feed_lookback) == (4, 5)
    assert research.budgets == {
        "market_feed": Budget(10, 12, 40),
        "ticker_feed": Budget(6, 6, 25),
        "company_file": Budget(12, 18, 50),
    }
    assert list(research.budgets) == list(BUDGETED) == [p for p in PRODUCTS if p != "reviewer"]
    assert research.sample_one_in == 5
    assert len(universe.membership.members) == 10


def test_the_research_digest_changes_with_any_setting_that_shapes_output(tmp_path: Path) -> None:
    directory = copy_starter(tmp_path)
    before = load_universe(directory).research
    assert before.digest() == load_universe(directory).research.digest()
    edit(directory, "feed_lookback = 5", "feed_lookback = 6")
    assert load_universe(directory).research.digest() != before.digest()
    assert before.to_data()["agents"]["reviewer"]["timeout"] == "15m"
    assert before.to_data()["budgets"]["ticker_feed"] == {
        "max_searches": 6,
        "max_fetches": 6,
        "max_turns": 25,
    }
    assert "reviewer" not in before.to_data()["budgets"]
    lookback_six = load_universe(directory).research.digest()
    edit(directory, "concurrency = 4", "concurrency = 1")
    assert load_universe(directory).research.digest() == lookback_six  # changes no output
    edit(directory, "max_turns = 25", "max_turns = 30")
    assert load_universe(directory).research.digest() != lookback_six


@pytest.mark.parametrize("role", PRODUCTS)
def test_backend_selection_preserves_the_claude_digest_and_distinguishes_codex(
    tmp_path: Path, role: str
) -> None:
    directory = copy_starter(tmp_path)
    legacy = load_universe(directory).research
    assert legacy.digest() == "27d4c2f5eb536cd61f0e28ae7acc1dd913cf8725f2ab788c47b00d9f68f8c9c9"
    edit(directory, f"[research.{role}]\n", f'[research.{role}]\nbackend = "claude"\n')
    assert load_universe(directory).research.digest() == legacy.digest()
    edit(directory, 'backend = "claude"', 'backend = "codex"')
    changed = load_universe(directory).research
    assert changed.agents[role].backend == "codex"
    assert changed.to_data()["agents"][role]["provider"] == "codex"
    assert changed.digest() != legacy.digest()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('calendar = "XNYS"\n', "", "calendar: missing"),
        ('calendar = "XNYS"', 'calendar = "NOPE"', "unknown exchange calendar"),
        ("schema_version = 1", "schema_version = 2", "schema_version: expected 1"),
        ('collection_window = "30d"', "collection_window = 30", "collection_window: expected"),
        ('collection_window = "30d"', 'collection_window = "0s"', "must be positive"),
        ('before_open = "1h"', 'before_open = "1d"', "cadence.before_open: before_open"),
        ('before_open = "1h"', 'after_close = "1h"', "cadence.before_open: missing"),
        ('decision_window = "1h"', 'decision_window = "0s"', "decision_window: must be"),
        ("retries = 2", 'retries = "2"', r"capture\.retries: expected a whole number"),
        ("[research.reviewer]\n", "[research.reviewers]\n", r"research\.reviewer: missing"),
        ('effort = "high"', 'effort = "huge"', r"research\.company_file\.effort: expected one"),
        ('effort = "high"', 'effort = "high"\nvoice = "x"', r"company_file\.voice: unknown key"),
        (
            'effort = "high"',
            'effort = "high"\nbackend = "other"',
            r"company_file\.backend: expected one",
        ),
        (
            "sample_one_in = 5",
            "sample_one_in = 5\nbackend = 1",
            r"reviewer\.backend: expected a non-empty string",
        ),
        ("concurrency = 4", "concurrency = 0", r"research\.concurrency: expected"),
        ("feed_lookback = 5", "feed_lookback = 0", r"research\.feed_lookback: expected"),
        ('"filing", "company"', '"filing", "blog"', r"research\.sources: expected kinds"),
        ('"filing", "company"', '"filing", "filing"', r"research\.sources: source kinds must"),
        ("schema_version = 1", "schema_version = 1\ncolour = 1", "colour: unknown key"),
        ("max_searches = 6\n", "", r"research\.ticker_feed\.max_searches: missing"),
        ("max_fetches = 18", "max_fetches = 0", r"company_file\.max_fetches: expected a whole"),
        ("max_turns = 40", "max_turns = -1", r"market_feed\.max_turns: expected a whole"),
        ("max_searches = 10", "max_searches = 1.5", r"market_feed\.max_searches: expected"),
        (
            '[research.reviewer]\nmodel = "sonnet"',
            '[research.reviewer]\nmax_turns = 9\nmodel = "sonnet"',
            r"research\.reviewer\.max_turns: unknown key",
        ),
        ("sample_one_in = 5", "sample_one_in = 0", r"reviewer\.sample_one_in: expected a whole"),
        ("sample_one_in = 5", "sample_one_in = 0.2", r"reviewer\.sample_one_in: expected"),
        (
            'effort = "high"',
            'effort = "high"\nsample_one_in = 5',
            r"company_file\.sample_one_in: unknown key",
        ),
    ],
)
def test_a_missing_unknown_or_mistyped_key_is_a_config_error_naming_it(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    directory = copy_starter(tmp_path)
    edit(directory, old, new)
    with pytest.raises(ConfigError, match=message):
        load_universe(directory)


def test_the_reviewers_sample_is_one_in_five_unless_it_says_otherwise(tmp_path: Path) -> None:
    directory = copy_starter(tmp_path)
    before = load_universe(directory).research
    assert before.to_data()["sample_one_in"] == SAMPLE_ONE_IN == 5
    edit(directory, "sample_one_in = 5\n", "")
    assert load_universe(directory).research == before
    edit(directory, "[research.reviewer]\n", "[research.reviewer]\nsample_one_in = 3\n")
    other = load_universe(directory).research
    assert other.sample_one_in == 3
    assert other.digest() != before.digest()


def test_a_directory_needs_both_files_valid_toml_and_a_readable_name(tmp_path: Path) -> None:
    directory = copy_starter(tmp_path)
    (directory / MEMBERS_FILE).unlink()
    with pytest.raises(ConfigError, match=f"{MEMBERS_FILE}: missing"):
        load_universe(directory)
    (directory / SETTINGS_FILE).write_text("calendar = \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_universe(directory)
    (directory / SETTINGS_FILE).unlink()
    with pytest.raises(ConfigError, match=f"{SETTINGS_FILE}: missing"):
        load_universe(directory)
    with pytest.raises(ConfigError, match="a universe name is"):
        load_universe(copy_starter(tmp_path, "Starter_2"))


def test_every_universe_under_a_root_loads_by_name(tmp_path: Path) -> None:
    copy_starter(tmp_path, "a")
    copy_starter(tmp_path, "b")
    (tmp_path / "README").write_text("ignored", encoding="utf-8")
    assert list(load_universes(tmp_path)) == ["a", "b"]
    with pytest.raises(ConfigError, match="not a directory"):
        load_universes(tmp_path / "none")
