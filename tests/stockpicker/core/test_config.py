import re
import shutil
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.config import (
    CLAUDE,
    CODEX,
    CONFIG_FILE,
    SCHEMA_VERSION,
    Agent,
    PickerConfig,
    load_experiment,
    load_experiments,
)
from stockpicker.core.ids import CONTENT_ID, HASH_LENGTH, digest
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import Money

REPO = Path(__file__).resolve().parents[3]
MVP = REPO / "experiments" / "mvp"


def copy_mvp(root: Path, name: str = "mvp") -> Path:
    shutil.copytree(MVP, root / name)
    return root / name


def edit(directory: Path, old: str, new: str) -> None:
    path = directory / CONFIG_FILE
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def ids(directory: Path) -> dict[str, str]:
    return {p.name: p.id for p in load_experiment(directory).pickers}


def test_the_mvp_experiment_loads_with_its_decided_values() -> None:
    config = load_experiment(MVP)
    assert config.name == "mvp"
    assert config.schema_version == SCHEMA_VERSION
    assert config.universe == "starter"
    assert config.portfolio.starting_cash == Money(Decimal(100000), "USD")
    assert config.portfolio.trade_cost_bps == Decimal(5)
    assert config.portfolio.max_position_weight == Decimal("0.2")
    assert config.portfolio.long_only
    assert config.portfolio.fractional_shares
    picker = config.pickers[0]
    assert (picker.name, picker.kind, picker.baseline, picker.repeats) == ("mvp", CLAUDE, False, 3)
    assert picker.agent == Agent("sonnet", "medium", timedelta(minutes=20), 2)
    assert picker.prompt == (MVP / "prompt.md").read_text(encoding="utf-8")


def test_the_mvp_experiment_lists_its_three_baselines_after_its_picker() -> None:
    config = load_experiment(MVP)
    rows = [(p.name, p.kind, p.baseline, p.repeats, dict(p.settings)) for p in config.pickers]
    assert rows == [
        ("mvp", "claude", False, 3, {}),
        ("index", "buy-and-hold-index", True, 1, {}),
        ("equal-weight", "equal-weight", True, 1, {}),
        ("random", "random", True, 1, {"seed": 1}),
    ]
    assert all(p.agent is None and p.prompt == "" for p in config.pickers[1:])
    assert [p.key for p in config.pickers] == [
        "pickers.mvp",
        "baselines.index",
        "baselines.equal-weight",
        "baselines.random",
    ]


def test_a_picker_configuration_s_id_is_its_name_and_a_content_hash(tmp_path: Path) -> None:
    for picker in load_experiment(MVP).pickers:
        match = CONTENT_ID.fullmatch(picker.id)
        assert match is not None
        assert match["name"] == picker.name
    # Stable: the same content in another directory has the same IDs.
    assert ids(copy_mvp(tmp_path, "again")) == ids(MVP)


def test_picker_backend_changes_identity_only_for_codex(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    legacy = ids(MVP)
    edit(directory, "[pickers.mvp]", '[pickers.mvp]\nbackend = "claude"')
    assert ids(directory) == legacy
    assert load_experiment(directory).pickers[0].kind == CLAUDE

    edit(directory, 'backend = "claude"', 'backend = "codex"')
    picker = load_experiment(directory).pickers[0]
    assert picker.kind == CODEX
    assert picker.agent == Agent("sonnet", "medium", timedelta(minutes=20), 2, CODEX)
    assert {key for key, value in ids(directory).items() if value != legacy[key]} == {"mvp"}


@pytest.mark.parametrize("value", ['"unknown"', "3", '""'])
def test_picker_backend_is_strict(tmp_path: Path, value: str) -> None:
    directory = copy_mvp(tmp_path)
    edit(directory, "[pickers.mvp]", f"[pickers.mvp]\nbackend = {value}")
    with pytest.raises(ConfigError, match=r"pickers\.mvp\.backend"):
        load_experiment(directory)


@pytest.mark.parametrize(
    ("old", "new", "changed"),
    [
        ('model = "sonnet"', 'model = "opus"', {"mvp"}),
        ('effort = "medium"', 'effort = "high"', {"mvp"}),
        ("seed = 1", "seed = 2", {"random"}),
        ('kind = "equal-weight"', 'kind = "random"\nseed = 1', {"equal-weight"}),
        (
            "trade_cost_bps = 5",
            "trade_cost_bps = 6",
            {"mvp", "index", "equal-weight", "random"},
        ),
        (
            "max_position_weight = 0.2",
            "max_position_weight = 0.25",
            {"mvp", "index"} | {"random", "equal-weight"},
        ),
        ('timeout = "20m"', 'timeout = "30m"', set()),
        ("retries = 2", "retries = 0", set()),
        ("repeats = 3", "repeats = 5", set()),
    ],
)
def test_any_edit_but_timeout_retries_or_repeats_makes_a_new_configuration(
    tmp_path: Path, old: str, new: str, changed: set[str]
) -> None:
    before = ids(MVP)
    directory = copy_mvp(tmp_path)
    edit(directory, old, new)
    after = ids(directory)
    assert {name for name in before if after[name] != before[name]} == changed


def test_a_prompt_edit_makes_a_new_configuration(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    (directory / "prompt.md").write_text("Pick carefully.\n", encoding="utf-8")
    before, after = ids(MVP), ids(directory)
    assert {name for name in before if after[name] != before[name]} == {"mvp"}


def test_several_picker_configurations_load_in_file_order_with_their_own_prompts(
    tmp_path: Path,
) -> None:
    directory = copy_mvp(tmp_path)
    (directory / "short.md").write_text("Be brief.\n", encoding="utf-8")
    edit(
        directory,
        "# Baselines:",
        '[pickers.brief]\nprompt = "short.md"\nmodel = "haiku"\neffort = "low"\n'
        'timeout = "5m"\nretries = 0\nrepeats = 1\n\n# Baselines:',
    )
    config = load_experiment(directory)
    brief: PickerConfig = config.pickers[1]
    assert [p.name for p in config.pickers][:2] == ["mvp", "brief"]
    assert (brief.prompt, brief.agent) == (
        "Be brief.\n",
        Agent("haiku", "low", timedelta(minutes=5), 0),
    )


def test_a_kind_s_own_settings_are_kept_for_the_kind_to_read() -> None:
    random = load_experiment(MVP).pickers[3]
    table = random.table()
    assert table.integer("seed", 0) == 1
    table.done()
    with pytest.raises(ConfigError, match=r"experiment\.toml: baselines\.random\.seed: unknown"):
        random.table().done()


def test_a_second_experiment_directory_loads_with_no_code_change(tmp_path: Path) -> None:
    copy_mvp(tmp_path, "alpha")
    other = copy_mvp(tmp_path, "beta")
    edit(other, "repeats = 3", "repeats = 1")
    (tmp_path / "README.txt").write_text("not an experiment", encoding="utf-8")
    loaded = load_experiments(tmp_path)
    assert list(loaded) == ["alpha", "beta"]
    assert (loaded["alpha"].pickers[0].repeats, loaded["beta"].pickers[0].repeats) == (3, 1)


def test_the_repository_experiments_directory_loads() -> None:
    assert list(load_experiments(REPO / "experiments")) == ["mvp"]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("schema_version = 2\n", "", "schema_version: missing"),
        ("schema_version = 2", "schema_version = 1", "schema_version: expected 2, got 1"),
        ('universe = "starter"\n', "", ": universe: missing"),
        ('universe = "starter"', 'universe = "Starter"', "universe: not a universe name"),
        ('universe = "starter"', 'universe = "starter"\nruns = 1', ": runs: unknown key"),
        ("[portfolio]", "[cadence]\nx = 1\n[portfolio]", ": cadence: unknown key"),
        ("starting_cash = 100000", "starting_cash = 0", "starting_cash: must be positive"),
        ("trade_cost_bps = 5", "trade_cost_bps = -1", "trade_cost_bps: cannot be negative"),
        ("trade_cost_bps = 5", "trade_cost_bps = inf", "trade_cost_bps: expected a finite"),
        ("starting_cash = 100000", "starting_cash = nan", "starting_cash: expected a finite"),
        ("max_position_weight = 0.2", "max_position_weight = 1.5", "max_position_weight: must be"),
        ('currency = "USD"', 'currency = "dollars"', "portfolio.currency: currency must be"),
        ("long_only = true", "long_only = 1", "long_only: expected true or false"),
        ("long_only = true", "long_only = true\nleverage = 2", "portfolio.leverage: unknown key"),
        ('effort = "medium"', 'effort = "turbo"', "pickers.mvp.effort: expected one of"),
        ('timeout = "20m"', 'timeout = "0m"', "pickers.mvp.timeout: must be positive"),
        ('timeout = "20m"', "timeout = 20", "pickers.mvp.timeout: expected a duration"),
        ("retries = 2", "retries = -1", "pickers.mvp.retries: expected a whole number"),
        (
            "repeats = 3",
            "repeats = 0",
            "pickers.mvp.repeats: expected a whole number of at least 1",
        ),
        ("repeats = 3\n", "", "pickers.mvp.repeats: missing"),
        ("repeats = 3", "repeats = 101", "pickers.mvp.repeats: must be at most 100, got 101"),
        ('prompt = "prompt.md"\n', "", "pickers.mvp.prompt: missing"),
        ("repeats = 3", 'repeats = 3\nkind = "claude"', "pickers.mvp.kind: unknown key"),
        ("[pickers.mvp]", "[pickers.Mvp]", "pickers.Mvp: a picker configuration or baseline"),
        ("[pickers.mvp]", "[pickers.1]", "pickers.1: a picker configuration or baseline name"),
        ("[baselines.index]", "[baselines.mvp]", "baselines.mvp: 'mvp' names a picker"),
        ('kind = "buy-and-hold-index"\n', "", "baselines.index.kind: missing"),
        ('kind = "buy-and-hold-index"', 'kind = "Index"', "kind: a picker kind is lower-case"),
        ("[baselines.index]", "[baselines]\nindex = 1\n[x]", "baselines.index: expected a table"),
        ("seed = 1", "seed = nan", "baselines.random.kind: its settings must be plain TOML"),
        ("seed = 1", "seed = 2026-12-01", "baselines.random.kind: its settings must be plain"),
    ],
)
def test_invalid_configs_are_rejected_with_a_clear_error(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    directory = copy_mvp(tmp_path)
    edit(directory, old, new)
    with pytest.raises(ConfigError, match=re.escape(str(directory / CONFIG_FILE)) + ".*" + message):
        load_experiment(directory)


def without(directory: Path, start: str, end: str | None, put: str = "") -> None:
    path = directory / CONFIG_FILE
    text = path.read_text(encoding="utf-8")
    cut = text.index(start)
    path.write_text(text[:cut] + put + (text[text.index(end) :] if end else ""), encoding="utf-8")


def test_the_pickers_and_baselines_tables_are_required_and_may_be_empty(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    without(directory, "# Baselines:", None)
    with pytest.raises(ConfigError, match="baselines: missing"):
        load_experiment(directory)
    without(directory, "# Picker configurations:", None, "[pickers]\n[baselines]\n")
    with pytest.raises(ConfigError, match="pickers: an experiment needs a picker configuration"):
        load_experiment(directory)
    baselines = copy_mvp(tmp_path, "baselines")
    without(baselines, "# Picker configurations:", "# Baselines:", "[pickers]\n")
    assert [p.name for p in load_experiment(baselines).pickers] == [
        "index",
        "equal-weight",
        "random",
    ]
    only = copy_mvp(tmp_path, "only")
    without(only, "# Baselines:", None, "[baselines]\n")
    assert [p.name for p in load_experiment(only).pickers] == ["mvp"]


def test_invalid_toml_is_a_config_error(tmp_path: Path) -> None:
    directory = copy_mvp(tmp_path)
    (directory / CONFIG_FILE).write_text("universe = = 1", encoding="utf-8")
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


def test_the_portfolio_rules_read_back_as_plain_data() -> None:
    assert load_experiment(MVP).portfolio.to_data() == {
        "starting_cash": "100000",
        "currency": "USD",
        "trade_cost_bps": "5",
        "max_position_weight": "0.2",
        "long_only": True,
        "fractional_shares": True,
    }


def test_a_configuration_describes_what_shapes_its_decisions() -> None:
    picker, *baselines = load_experiment(MVP).pickers
    prompt = (MVP / "prompt.md").read_bytes()
    assert picker.describe() == {
        "model": "sonnet",
        "effort": "medium",
        "prompt": digest(prompt)[:HASH_LENGTH],
    }
    assert [b.describe() for b in baselines] == [dict(b.settings) for b in baselines]
