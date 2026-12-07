"""The Claude picker's workspace: every item written fresh, notes carried, repairs explained."""

import json
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.data.store import MarketStore
from stockpicker.pickers.interface import Research
from stockpicker.pickers.workspace import (
    PACKAGE_PROTOCOL,
    PROTOCOL,
    Repair,
    WorkspaceInputs,
    build_workspace,
    instructions,
    read_output,
)
from tests.stockpicker.pickers.test_baselines import PRICES, briefing

RESEARCH = Research({"contents.md": "# Research\n", "AAPL.md": "# AAPL\n"})


def inputs(
    tmp_path: Path, notes: str = "", repair: Repair | None = None, research: Research = RESEARCH
) -> WorkspaceInputs:
    store = MarketStore(DataDir(tmp_path / "data").ensure())
    return WorkspaceInputs("Pick well.\n\n", briefing(), PRICES, notes, store, research, repair)


def workspace(tmp_path: Path) -> Path:
    directory = tmp_path / "ws"
    directory.mkdir()
    return directory


def test_the_workspace_holds_every_item_as_a_fresh_copy(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    build_workspace(directory, inputs(tmp_path, notes="I like AAPL.\n"))
    found = sorted(str(p.relative_to(directory)) for p in directory.rglob("*"))
    assert found == [
        "CLAUDE.md",
        "briefing.json",
        "notes.md",
        "prices",
        "prices/summary.csv",
        "research",
        "research/AAPL.md",
        "research/contents.md",
    ]
    assert not any(p.is_symlink() for p in directory.rglob("*"))
    assert (directory / "CLAUDE.md").read_text(encoding="utf-8") == PROTOCOL + "Pick well.\n"
    briefed = json.loads((directory / "briefing.json").read_text(encoding="utf-8"))
    assert briefed == briefing().to_data()
    assert (directory / "notes.md").read_text(encoding="utf-8") == "I like AAPL.\n"
    served = {p.name: p.read_text(encoding="utf-8") for p in (directory / "research").iterdir()}
    assert served == RESEARCH.files
    assert read_output(directory) == (None, "I like AAPL.\n")


def test_a_repair_workspace_holds_the_rejected_orders_and_the_problems(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    repair = Repair('{"orders": 1}', ("orders: expected a list", "AAPL: over the cap"))
    build_workspace(directory, inputs(tmp_path, repair=repair))
    text = (directory / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.startswith(PROTOCOL + "Pick well.\n")
    assert "## Fix your orders" in text
    assert "- orders: expected a list\n- AAPL: over the cap\n" in text
    assert read_output(directory) == ('{"orders": 1}', "")
    assert instructions("x\n").endswith("\nx\n")


def test_a_repair_with_no_orders_writes_none(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    build_workspace(directory, inputs(tmp_path, repair=Repair(None, ("orders.json is missing",))))
    assert not (directory / "orders.json").exists()


def test_the_workspace_must_start_empty(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    (directory / "stray").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        build_workspace(directory, inputs(tmp_path))


@pytest.mark.parametrize("name", ["../escape.md", "sub/AAPL.md", ".hidden"])
def test_a_research_file_name_must_be_plain(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="not a research file name"):
        build_workspace(workspace(tmp_path), inputs(tmp_path, research=Research({name: "x"})))


def test_research_file_names_must_differ_ignoring_case(tmp_path: Path) -> None:
    research = Research({"overview.md": "a", "OVERVIEW.md": "b"})
    with pytest.raises(ValueError, match="clash ignoring case"):
        build_workspace(workspace(tmp_path), inputs(tmp_path, research=research))


def test_with_no_research_the_directory_is_empty(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    build_workspace(directory, inputs(tmp_path, research=Research()))
    assert list((directory / "research").iterdir()) == []


def test_unreadable_output_counts_as_missing(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    (directory / "orders.json").write_bytes(b"\xff\xfe")
    (directory / "elsewhere.md").write_text("notes", encoding="utf-8")
    (directory / "notes.md").symlink_to(directory / "elsewhere.md")
    assert read_output(directory) == (None, "")


PRICE_FILES = {"AAPL.csv": "time\n", "summary.csv": "symbol,last_close\nAAPL,1\n"}


def test_a_packaged_workspace_holds_the_given_price_and_research_files(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    packaged = Research(RESEARCH.files, PRICE_FILES)
    build_workspace(directory, inputs(tmp_path, research=packaged))
    served = {p.name: p.read_text(encoding="utf-8") for p in (directory / "prices").iterdir()}
    assert served == PRICE_FILES
    text = (directory / "CLAUDE.md").read_text(encoding="utf-8")
    assert text == PACKAGE_PROTOCOL + "Pick well.\n"
    assert "fill at the next market open" in text
    assert "last_close" in text
    assert not any(p.is_symlink() for p in directory.rglob("*"))


def test_a_packaged_repair_workspace_keeps_the_package_protocol(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    packaged = Research(RESEARCH.files, PRICE_FILES)
    build_workspace(directory, inputs(tmp_path, repair=Repair(None, ("bad",)), research=packaged))
    text = (directory / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.startswith(PACKAGE_PROTOCOL)
    assert "- bad\n" in text
    assert instructions("x\n", packaged=True).startswith(PACKAGE_PROTOCOL)


def test_the_two_protocols_differ_only_in_where_prices_come_from_and_when_orders_fill() -> None:
    assert PROTOCOL != PACKAGE_PROTOCOL
    assert "fill at once" in PROTOCOL
    assert "fill at once" not in PACKAGE_PROTOCOL
    assert (
        PROTOCOL.split("## What to write")[1].split("Orders fill")[0]
        == (PACKAGE_PROTOCOL.split("## What to write")[1].split("Orders fill")[0])
    )


@pytest.mark.parametrize("name", ["../escape.csv", "sub/AAPL.csv", ".hidden"])
def test_a_price_file_name_must_be_plain(tmp_path: Path, name: str) -> None:
    packaged = Research(RESEARCH.files, {name: "x"})
    with pytest.raises(ValueError, match="not a price file name"):
        build_workspace(workspace(tmp_path), inputs(tmp_path, research=packaged))
