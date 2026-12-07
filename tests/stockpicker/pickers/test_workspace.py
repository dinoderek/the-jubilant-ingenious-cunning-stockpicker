"""The Claude picker's workspace: every item written fresh, notes carried, repairs explained."""

import json
from pathlib import Path

import pytest

from stockpicker.pickers.interface import Research
from stockpicker.pickers.workspace import (
    PROTOCOL,
    Repair,
    WorkspaceInputs,
    build_workspace,
    instructions,
    read_output,
)
from tests.stockpicker.pickers.test_baselines import briefing

PRICE_FILES = {"AAPL.csv": "time\n", "summary.csv": "symbol,last_close\nAAPL,1\n"}
RESEARCH = Research({"contents.md": "# Research\n", "AAPL.md": "# AAPL\n"}, PRICE_FILES)


def inputs(
    tmp_path: Path, notes: str = "", repair: Repair | None = None, research: Research = RESEARCH
) -> WorkspaceInputs:
    return WorkspaceInputs("Pick well.\n\n", briefing(), notes, research, repair)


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
        "prices/AAPL.csv",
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
    prices = {p.name: p.read_text(encoding="utf-8") for p in (directory / "prices").iterdir()}
    assert prices == PRICE_FILES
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


def test_with_no_research_or_prices_the_directories_are_empty(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    build_workspace(directory, inputs(tmp_path, research=Research()))
    assert list((directory / "research").iterdir()) == []
    assert list((directory / "prices").iterdir()) == []


def test_unreadable_output_counts_as_missing(tmp_path: Path) -> None:
    directory = workspace(tmp_path)
    (directory / "orders.json").write_bytes(b"\xff\xfe")
    (directory / "elsewhere.md").write_text("notes", encoding="utf-8")
    (directory / "notes.md").symlink_to(directory / "elsewhere.md")
    assert read_output(directory) == (None, "")


def test_the_protocol_says_orders_fill_at_the_next_open_from_the_last_close() -> None:
    assert "fill at the next market open" in PROTOCOL
    assert "last_close" in PROTOCOL
    assert "fill at once" not in PROTOCOL


@pytest.mark.parametrize("name", ["../escape.csv", "sub/AAPL.csv", ".hidden"])
def test_a_price_file_name_must_be_plain(tmp_path: Path, name: str) -> None:
    packaged = Research({}, {name: "x"})
    with pytest.raises(ValueError, match="not a price file name"):
        build_workspace(workspace(tmp_path), inputs(tmp_path, research=packaged))
