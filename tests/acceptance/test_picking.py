"""Acceptance: how pickers are served and filled: fills at the open, packages as the only
input, replay and live runs, and the cutoff guard. Through `sp`, on the fake source, the
fake `claude` and a fake clock."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.types import Symbol
from stockpicker.data.fills import SETTLE
from stockpicker.pickers.cutoff import load_table
from tests.acceptance.conftest import World
from tests.acceptance.world import at, fills, opening, packages, run_of
from tests.stockpicker.cli.run_harness import (
    AFTER_CUTOFF,
    BEFORE_CUTOFF,
    LATER,
    REPLAY,
    Setup,
)
from tests.stockpicker.data.fakes import FakeMarket, FakeOpens, FakeSource
from tests.stockpicker.pickers.fake_claude_install import Settings
from tests.stockpicker.runner.simulated import (
    HISTORIES,
    HOUR,
    KO,
    MEMBERS,
    OPENS,
    PICKER,
    TICKS,
)

ONE_TICK = ("--from", "2026-12-01T00:00:00Z", "--to", at(TICKS[0]))
REPEATED = PICKER.replace("repeats = 1", "repeats = 2")
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def test_orders_fill_at_the_open_no_picker_sees_and_a_symbol_without_one_is_rejected(
    world: World,
) -> None:
    opens = {session: dict(prices) for session, prices in OPENS.items()}
    del opens[opening(TICKS[0])][KO]  # before any run holds it
    harness = world(Setup(market=FakeMarket(FakeSource(HISTORIES), FakeOpens(opens))))
    result = harness.at(LATER).run(*REPLAY)
    assert result.code == 0, result.err
    # Each run's order for KO is rejected; its others fill.
    assert result.out[-3] == f"tick {at(TICKS[0])}: 3 runs, 3 filled, 6 fills, 3 rejected orders"

    lean = run_of(harness, "lean")
    events = harness.events(lean)
    for tick, instant in enumerate(TICKS[:3], start=1):
        filled = fills(events, tick)
        assert filled
        for symbol, fill in filled.items():
            assert Decimal(fill.data["price"]) == opens[opening(instant)][Symbol(symbol)]
    assert KO not in fills(events, 1)
    shown = harness.sp("tick", "show", lean, "1").out
    rejected = shown.index("      detail: KO has no opening price in the tick's fill prices")
    assert shown[rejected + 1] == "      reason: no_opening_price"

    # No picker session was served the opening prices its tick fills at, in any file it
    # was given: the bars' opens are their closes, so only a fill price could carry one.
    for call, instant in zip(harness.claude.calls(), TICKS, strict=False):
        texts = [*call["price_files"].values(), *call["research"].values()]
        texts += [call[name] for name in ("notes.md", "CLAUDE.md", "briefing.json")]
        served = {number for text in texts for number in NUMBER.findall(text)}
        assert not served & {str(price) for price in opens[opening(instant)].values()}


def test_runs_at_one_package_are_served_its_files_alike_and_nothing_else(world: World) -> None:
    harness = world(Setup(pickers=REPEATED))
    result = harness.at(LATER).run("--from", REPLAY[1], "--to", at(TICKS[1]))
    assert result.code == 0, result.err

    by_tick: dict[str, list[dict[str, Any]]] = {}
    for call in harness.claude.calls():
        by_tick.setdefault(max(n for n in call["research"] if n.startswith("market")), []).append(
            call
        )
    assert len(by_tick) == 2
    for first, second in by_tick.values():
        assert first["research"] == second["research"]
        assert first["price_files"] == second["price_files"]
        assert first["files"] == second["files"]
        for name in first["files"]:
            assert name in ("CLAUDE.md", "briefing.json", "notes.md") or name.startswith(
                ("prices/", "research/")
            )
    later = by_tick[max(by_tick)]
    assert [call["notes.md"] for call in later] == ["fake notes at tick 1\n"] * 2


def test_a_tick_with_no_package_does_not_run(world: World) -> None:
    down = FakeMarket(FakeSource(HISTORIES, fail=[0]), FakeOpens(OPENS))
    harness = world(Setup(market=down))
    assert harness.at(BEFORE_CUTOFF).run().code == 1
    late = harness.at(AFTER_CUTOFF).run()
    assert late.out[-1] == f"tick {at(TICKS[0])}: 3 runs, 3 waiting for a package"
    assert harness.sessions() == (0, 0, 0, 0)
    for run in harness.runs():
        assert [e.tick for e in harness.events(run)] == [0]


def test_a_replay_run_walks_the_saved_packages_and_a_live_run_takes_the_newest(
    world: World,
) -> None:
    harness = world()
    replay = harness.at(LATER).run(*REPLAY)
    assert replay.code == 0, replay.err
    walked = packages(replay)
    replayed = harness.runs()
    for run in replayed:
        events = harness.events(run)
        assert events[0].data["replay"] is True
        assert [e.data["package"] for e in events if e.kind == "package"] == walked
        assert all(e.data["replay"] is True for e in events if e.kind == "package")
    index = harness.events(run_of(harness, "index"))
    assert {s: Decimal(f.data["price"]) for s, f in fills(index, 1).items()} == dict(
        OPENS[opening(TICKS[0])]
    )

    newest = TICKS[5]
    assert harness.at(newest - timedelta(minutes=30)).run().out[1] == "runs: 3, 3 new"
    decided = harness.at(newest + timedelta(minutes=1)).run()
    assert decided.code == 0, decided.err
    [package] = packages(decided)
    harness.at(newest + HOUR + SETTLE + timedelta(minutes=1)).run()
    for run in set(harness.runs()) - set(replayed):
        events = harness.events(run)
        assert events[0].data["replay"] is False
        assert [e.data["package"] for e in events if e.kind == "package"] == [package]
        assert "execution" in [e.step for e in events if e.tick == 1]
    for run in replayed:
        assert max(e.tick for e in harness.events(run)) == 3


@pytest.fixture
def cutoff_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Sets the cutoff table every session's guard loads, for this test, to one listing
    sonnet's exact ID with the given cutoff month. The picker, researcher and reviewer
    guards all load the table by calling `load_table()` with no path, so its default is
    replaced."""

    def use(cutoff: str) -> None:
        path = tmp_path / "models.toml"
        path.write_text(
            f'margin = "30d"\n\n[[models]]\nid = "claude-sonnet-5-5"\ncutoff = "{cutoff}"\n'
            'source = "https://example.com/models"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(load_table, "__defaults__", (path,))

    return use


@dataclass(frozen=True)
class Guarded:
    """A cutoff-guard case: the fake's settings, the table's sonnet cutoff month (the
    repo's table if empty), and how the refusal ends (empty: no refusal)."""

    settings: Settings
    cutoff: str
    refused: str


@pytest.mark.parametrize(
    "case",
    [
        Guarded(
            Settings(model="claude-unknown-9"), "", "claude-unknown-9 is not in the cutoff table"
        ),
        Guarded(
            Settings(claim="2026-11"),
            "",
            "claims a cutoff of 2026-11, later than its published 2026-06;"
            " refused at 2026-12-01T13:30:00Z",
        ),
        Guarded(
            Settings(),
            "2026-11",
            "so with the margin it runs only after 2026-12-31T00:00:00Z,"
            " not at 2026-12-01T13:30:00Z",
        ),
        Guarded(Settings(claim="2025-01"), "", ""),
    ],
    ids=["unknown-id", "later-claim", "within-the-margin", "earlier-claim"],
)
def test_the_cutoff_guard_refuses_a_model_that_may_know_the_tick_by_the_id_it_reports(
    world: World, cutoff_table: Callable[[str], None], case: Guarded
) -> None:
    settings, cutoff, refused = case.settings, case.cutoff, case.refused
    if cutoff:
        cutoff_table(cutoff)
    harness = world(Setup(settings=settings))
    result = harness.at(LATER).run(*ONE_TICK)
    assert result.code == 0, result.err
    # Researcher sessions: each refused output is a gap of the package.
    [package] = packages(result)
    lines = harness.sp("package", "show", package).out
    gaps = [line for line in lines if ": refused: " in line]
    if refused:
        # The market feed and every company file; with no company file, every member is
        # withheld, its ticker feed with it.
        assert len(gaps) == 1 + len(MEMBERS)
        guarded = ": refused: refused by the cutoff guard: the model "
        assert all(guarded in line and line.endswith(refused) for line in gaps), gaps
        assert "  withheld: AAPL, KO, MSFT" in lines
    else:
        assert gaps == []
        assert "  withheld: none" in lines
    lean = run_of(harness, "lean")
    shown = harness.sp("tick", "show", lean, "1").out
    errors = [line for line in shown if line.startswith("  error: ")]
    if refused:
        [error] = errors
        assert error.endswith(refused)
        assert fills(harness.events(lean), 1) == {}
    else:
        assert errors == ["  error: null"]
        assert fills(harness.events(lean), 1)
    # The claim is asked once per reported model ID, unless the table refuses it first.
    assert harness.claude.claims() == (
        [] if "not in" in refused or cutoff else ["claude-sonnet-5-5"]
    )


def test_the_cutoff_guard_refuses_a_reviewer_session_by_the_id_it_reports(world: World) -> None:
    harness = world()
    settings = harness.universe / "universe.toml"
    text = settings.read_text(encoding="utf-8")
    reviewer = text.index("[research.reviewer]")
    edited = text[:reviewer] + text[reviewer:].replace('"sonnet"', '"claude-unknown-9"', 1)
    settings.write_text(edited, encoding="utf-8")
    result = harness.at(LATER).run(*ONE_TICK)
    assert result.code == 0, result.err
    [package] = packages(result)
    lines = harness.sp("package", "show", package).out
    gaps = [line for line in lines if ": refused: " in line]
    # The market feed and every company file, so every member is withheld.
    assert len(gaps) == 1 + len(MEMBERS)
    reviewed = ": refused: the reviewer: refused by the cutoff guard: the model claude-unknown-9"
    assert all(reviewed in line and line.endswith(" is not in the cutoff table") for line in gaps)
    assert "  withheld: AAPL, KO, MSFT" in lines
