import re
import shutil
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.clock import IntervalCadence, SessionCadence
from stockpicker.core.config import (
    CONFIG_FILE,
    SCHEMA_VERSION,
    CaptureSettings,
    ExperimentConfig,
    RunSpec,
    load_experiment,
    load_experiments,
)
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import Money, parse_symbol

REPO = Path(__file__).resolve().parents[3]
MVP = REPO / "experiments" / "mvp"
DOW = [
    *("AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS"),
    *("GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM", "MRK"),
    *("MSFT", "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "VZ", "WMT"),
]


def copy_mvp(root: Path, name: str = "mvp") -> Path:
    shutil.copytree(MVP, root / name)
    return root / name


def edit(directory: Path, old: str, new: str) -> None:
    path = directory / CONFIG_FILE
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_mvp_experiment_loads_with_its_decided_values() -> None:
    config = load_experiment(MVP)
    assert config.name == "mvp"
    assert config.schema_version == SCHEMA_VERSION
    assert [str(s) for s in config.universe.symbols] == DOW
    assert config.universe.calendar == "XNYS"
    assert config.portfolio.starting_cash == Money(Decimal(100000), "USD")
    assert config.portfolio.trade_cost_bps == Decimal(5)
    assert config.portfolio.max_position_weight == Decimal("0.2")
    assert config.portfolio.long_only
    assert config.portfolio.fractional_shares
    assert config.picker.model == config.researcher.agent.model == "sonnet"
    assert config.picker.effort == config.researcher.agent.effort == "medium"
    assert config.dossier_max_age == timedelta(days=7)
    assert config.timing.cadence == SessionCadence(timedelta(minutes=15))
    assert config.timing.decision_window == timedelta(hours=4)
    assert config.runs == 1
    assert config.prompt.startswith("# Your goal")
    assert config.prompt_file == "prompt.md"
    assert config.capture == CaptureSettings(
        retries=2, backoff=timedelta(seconds=30), lookback=timedelta(days=30)
    )


def test_the_mvp_experiment_names_its_picker_kind_and_baselines() -> None:
    config = load_experiment(MVP)
    source = MVP / CONFIG_FILE
    assert config.run_specs == (
        RunSpec("picker", "claude", 1, False, {}, source, "picker"),
        RunSpec("index", "buy-and-hold-index", 1, True, {}, source, "baselines.index"),
        RunSpec("equal-weight", "equal-weight", 1, True, {}, source, "baselines.equal-weight"),
        RunSpec("random", "random", 1, True, {"seed": 1}, source, "baselines.random"),
    )


def test_a_kind_s_own_settings_are_kept_for_the_kind_to_read(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    edit(directory, 'kind = "claude"', 'kind = "claude"\ntemperature = 0.5')
    edit(directory, "runs = 1", "runs = 2")
    picker = load_experiment(directory).run_specs[0]
    assert (picker.count, picker.settings) == (2, {"temperature": 0.5})
    table = picker.table()
    assert table.number("temperature") == Decimal("0.5")
    table.done()
    with pytest.raises(ConfigError, match=r"experiment\.toml: picker\.temperature: unknown key"):
        picker.table().done()


def test_durations_are_typed_durations() -> None:
    config = load_experiment(MVP)
    for value in (
        config.dossier_max_age,
        config.timing.decision_window,
        config.picker.timeout,
        config.researcher.agent.timeout,
        config.capture.backoff,
        config.capture.lookback,
    ):
        assert isinstance(value, timedelta)


def test_a_five_minute_cadence_needs_only_the_cadence_table_changed(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path, "fast")
    edit(directory, 'kind = "session"\nafter_close = "15m"', 'kind = "interval"\nevery = "5m"')
    config = load_experiment(directory)
    assert config.timing.cadence == IntervalCadence(timedelta(minutes=5))
    assert config.name == "fast"


def test_a_second_experiment_directory_loads_with_no_code_change(tmp_path: Path) -> None:
    copy_mvp(tmp_path, "alpha")
    other = copy_mvp(tmp_path, "beta")
    edit(other, "runs = 1", "runs = 3")
    (other / "prompt.md").write_text("Pick carefully.\n", encoding="utf-8")
    (tmp_path / "README.txt").write_text("not an experiment", encoding="utf-8")
    loaded = load_experiments(tmp_path)
    assert list(loaded) == ["alpha", "beta"]
    assert loaded["beta"].runs == 3
    assert loaded["beta"].prompt == "Pick carefully.\n"
    assert loaded["alpha"].runs == 1


def test_the_repository_experiments_directory_loads() -> None:
    assert list(load_experiments(REPO / "experiments")) == ["mvp"]


def test_the_fingerprint_changes_with_the_config_or_the_prompt(tmp_path: Path) -> None:
    base = load_experiment(copy_mvp(tmp_path, "a")).fingerprint
    assert re.fullmatch(r"[0-9a-f]{64}", base)
    assert load_experiment(copy_mvp(tmp_path, "b")).fingerprint == base
    edited_config = copy_mvp(tmp_path, "c")
    edit(edited_config, "runs = 1", "runs = 2")
    edited_prompt = copy_mvp(tmp_path, "d")
    (edited_prompt / "prompt.md").write_text("different", encoding="utf-8")
    prints = {
        load_experiment(edited_config).fingerprint,
        load_experiment(edited_prompt).fingerprint,
    }
    assert len(prints | {base}) == 3


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("schema_version = 1\n", "", "schema_version: missing"),
        ("schema_version = 1", "schema_version = 2", "schema_version: expected 1, got 2"),
        ("runs = 1\n", "", "runs: missing"),
        ("runs = 1", "runs = 0", "runs: expected a whole number of at least 1"),
        ("runs = 1", 'runs = "1"', "runs: expected a whole number"),
        ("runs = 1\n", "runs = 1\nbonus = 1\n", ": bonus: unknown key"),
        ("[portfolio]", "bonus = 1\n[portfolio]", "cadence.bonus: unknown key"),
        ('after_close = "15m"', 'after_close = "99999999999d"', "after_close: duration out of"),
        ('calendar = "XNYS"', 'calendar = "NOPE"', "universe.calendar: unknown exchange"),
        ('"AAPL", "AMGN"', '"AAPL", "AAPL"', "universe.symbols: symbols must be unique"),
        ('"AAPL", "AMGN"', '"aapl", "AMGN"', "universe.symbols: not a ticker symbol"),
        ("symbols = [", "tickers = [", "universe.symbols: missing"),
        ('after_close = "15m"', 'after_close = "15 minutes"', "cadence.after_close: expected"),
        ('after_close = "15m"', "after_close = 15", "cadence.after_close: expected a duration"),
        ('after_close = "15m"', 'after_close = "1d"', "cadence.after_close: after_close must"),
        ('after_close = "15m"', 'after_close = "15m"\nevery = "5m"', "cadence.every: unknown key"),
        (
            'kind = "session"\nafter_close = "15m"',
            'kind = "interval"\nevery = "1d"',
            "cadence.every: every must be positive and under one day",
        ),
        ('kind = "session"', 'kind = "weekly"', "cadence.kind: expected one of session, interval"),
        ('decision_window = "4h"', 'decision_window = "0s"', "decision_window: must be positive"),
        ("starting_cash = 100000", "starting_cash = 0", "starting_cash: must be positive"),
        ("trade_cost_bps = 5", "trade_cost_bps = -1", "trade_cost_bps: cannot be negative"),
        ("trade_cost_bps = 5", "trade_cost_bps = inf", "trade_cost_bps: expected a finite"),
        ("starting_cash = 100000", "starting_cash = nan", "starting_cash: expected a finite"),
        ("starting_cash = 100000", "starting_cash = inf", "starting_cash: expected a finite"),
        ("max_position_weight = 0.2", "max_position_weight = nan", "weight: expected a finite"),
        ("max_position_weight = 0.2", "max_position_weight = 1.5", "max_position_weight: must be"),
        ('currency = "USD"', 'currency = "dollars"', "portfolio.currency: currency must be"),
        ("long_only = true", "long_only = 1", "long_only: expected true or false"),
        ('dossier_max_age = "7d"', 'dossier_max_age = "0d"', "dossier_max_age: must be positive"),
        ('effort = "medium"', 'effort = "turbo"', "picker.effort: expected one of"),
        ('timeout = "20m"', 'timeout = "0m"', "picker.timeout: must be positive"),
        ("retries = 2", "retries = -1", "picker.retries: expected a whole number"),
        ("concurrency = 4", "concurrency = 0", "researcher.concurrency: expected"),
        ("concurrency = 4", 'concurrency = 4\nmodel2 = "x"', "researcher.model2: unknown key"),
        ("[capture]\nretries = 2", "[capture]\nretries = -1", "capture.retries: expected"),
        ('backoff = "30s"', "backoff = 30", "capture.backoff: expected a duration"),
        ('lookback = "30d"', 'lookback = "0s"', "capture.lookback: must be positive"),
        ('lookback = "30d"', 'lookback = "30d"\nextra = 1', "capture.extra: unknown key"),
        ("[capture]", "[capturing]", "capture: missing"),
        ('kind = "claude"\n', "", "picker.kind: missing"),
        ('kind = "claude"', 'kind = "Claude"', "picker.kind: a picker kind is lower-case"),
        ("[baselines.index]", "[baselines.Index]", "baselines.Index: a baseline name is"),
        ("[baselines.index]", "[baselines.picker]", "baselines.picker: a baseline name is"),
        ("[baselines.index]", "[baselines.1]", "baselines.1: a baseline name is"),
        ('kind = "buy-and-hold-index"\n', "", "baselines.index.kind: missing"),
        ("[baselines.index]", "[baselines]\nindex = 1\n[x]", "baselines.index: expected a table"),
    ],
)
def test_invalid_configs_are_rejected_with_a_clear_error(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    directory = copy_mvp(tmp_path)
    edit(directory, old, new)
    with pytest.raises(ConfigError, match=re.escape(str(directory / CONFIG_FILE)) + ".*" + message):
        load_experiment(directory)


def test_the_baselines_table_is_required_and_may_be_empty(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    text = (directory / CONFIG_FILE).read_text(encoding="utf-8")
    start, end = text.index("[baselines.index]"), text.index("[researcher]")
    (directory / CONFIG_FILE).write_text(text[:start] + text[end:], encoding="utf-8")
    with pytest.raises(ConfigError, match="baselines: missing"):
        load_experiment(directory)
    (directory / CONFIG_FILE).write_text(text[:start] + "[baselines]\n" + text[end:])
    assert [s.name for s in load_experiment(directory).run_specs] == ["picker"]


def test_invalid_toml_is_a_config_error(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    (directory / CONFIG_FILE).write_text("runs = = 1", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_experiment(directory)


def test_a_non_utf8_config_is_a_config_error(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    (directory / CONFIG_FILE).write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_experiment(directory)


def test_a_directory_without_a_config_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(ConfigError, match="missing; an experiment directory needs"):
        load_experiments(tmp_path)


def test_a_missing_experiments_root_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a directory"):
        load_experiments(tmp_path / "nope")


@pytest.mark.parametrize(
    ("prompt", "message"),
    [
        ("../prompt.md", "Markdown file name beside the config"),
        ("sub/prompt.md", "Markdown file name beside the config"),
        ("prompt.txt", "Markdown file name beside the config"),
        ("absent.md", "does not exist"),
    ],
)
def test_the_prompt_must_be_a_markdown_file_beside_the_config(
    tmp_path: Path, prompt: str, message: str
) -> None:
    directory = copy_mvp(tmp_path)
    edit(directory, 'prompt = "prompt.md"', f'prompt = "{prompt}"')
    with pytest.raises(ConfigError, match=message):
        load_experiment(directory)


def test_the_prompt_must_be_non_empty_utf8(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    (directory / "prompt.md").write_text("  \n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"prompt\.md is empty"):
        load_experiment(directory)
    (directory / "prompt.md").write_bytes(b"\xff\xfe\xfa")
    with pytest.raises(ConfigError, match="not UTF-8"):
        load_experiment(directory)


def test_symbols_are_parsed_into_symbol_values() -> None:
    config: ExperimentConfig = load_experiment(MVP)
    assert config.universe.symbols[0] == parse_symbol("AAPL")
