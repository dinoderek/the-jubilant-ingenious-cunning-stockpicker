"""Acceptance: what a tick is served is saved once, by instant, with content IDs: the
universe, the package and its price set, held symbols, past instants and the IDs every
tick records. Through `sp`, on the fake source, the fake `claude` and a fake clock."""

from __future__ import annotations

from decimal import Decimal

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.data.store import MarketStore
from tests.acceptance.conftest import World
from tests.acceptance.world import KO_LEAVES, at, fills, opening, packages, run_of, shown
from tests.stockpicker.cli.run_harness import LATER, REPLAY, Setup
from tests.stockpicker.data.fakes import bar, history
from tests.stockpicker.runner.simulated import AAPL, CLOSES, KO, OPENS, TICKS

ONE_TICK = ("--from", "2026-12-01T00:00:00Z", "--to", at(TICKS[0]))


def test_a_universe_answers_by_instant_keeps_its_answer_and_refuses_before_valid_from(
    world: World,
) -> None:
    harness = world(Setup(members=KO_LEAVES))
    first = harness.at(LATER).run(*REPLAY)
    assert first.code == 0, first.err
    universes = [shown(harness, package)["universe"] for package in packages(first)]
    assert universes[1] == universes[2] != universes[0]
    without_ko = harness.sp("universe", "show", universes[1]).out
    assert without_ko == [
        f"universe {universes[1]}: sim, 2 symbols",
        "symbols: AAPL, MSFT",
        f"resolved at: {at(TICKS[1])}, {at(TICKS[2])}",
    ]
    assert harness.sp("universe", "show", universes[0]).out[1] == "symbols: AAPL, KO, MSFT"

    # KO stays after all: the instants already answered keep their saved answer, and the
    # next instant follows the file, with KO back in.
    members = harness.universe / "members.toml"
    text = members.read_text(encoding="utf-8")
    members.write_text(text.replace(', left = "2026-12-02T00:00:00Z"', ""), encoding="utf-8")
    longer = harness.run("--from", REPLAY[1], "--to", at(TICKS[3]))
    assert longer.code == 0, longer.err
    assert longer.out[2] == "packages: 1 collected, 3 reused"
    assert harness.sp("universe", "show", universes[1]).out == without_ko
    assert shown(harness, packages(longer)[0])["universe"] == universes[0]

    files = harness.files()
    early = harness.run("--from", "2026-09-01T00:00:00Z", "--to", "2026-09-03T00:00:00Z")
    assert early.code == 1
    assert "before the membership's valid-from" in early.err[0]
    assert harness.files() == files


def test_a_package_names_a_price_set_and_research_set_saved_once_for_its_instant(
    world: World,
) -> None:
    harness = world()
    first = harness.at(LATER).run(*ONE_TICK)
    assert first.code == 0, first.err
    [package] = packages(first)
    lines = harness.sp("package", "show", package).out
    ids = shown(harness, package)
    assert lines[:3] == [
        f"package {package}: sim at {at(TICKS[0])}",
        f"universe {ids['universe']}: AAPL, KO, MSFT",
        f"price set {ids['price']}: 3 symbols",
    ]
    assert lines[5].startswith(f"research set {ids['research']}: feeds of 2 ticks, 3 company")
    files = harness.files()
    assert any(name.startswith("packages/") for name in files)

    # A bar restated after the package was saved changes nothing it serves.
    restated = {AAPL: history(bar(CLOSES[3], "99"))}
    MarketStore(DataDir(harness.data)).write(restated, LATER, "fake")
    files = harness.files()
    again = harness.run(*ONE_TICK)
    assert again.code == 0, again.err
    assert again.out[2:] == ["packages: 0 collected, 1 reused", "nothing to do"]
    assert harness.files() == files
    assert harness.sp("package", "show", package).out == lines


def test_a_symbol_the_universe_drops_stays_priced_and_tradable_by_the_runs_holding_it(
    world: World,
) -> None:
    harness = world(Setup(members=KO_LEAVES))
    result = harness.at(LATER).run(*REPLAY)
    assert result.code == 0, result.err
    later = harness.sp("package", "show", packages(result)[1]).out
    assert later[1].endswith(": AAPL, MSFT")
    assert later[3:5] == ["  held: KO", "  missing: none"]
    assert later[-2:] == [
        f"fill prices: the session opening {at(opening(TICKS[1]))}, from fake",
        "  missing: none",
    ]
    # The index baseline bought KO at the first tick and keeps it, valued every tick.
    index = run_of(harness, "index")
    state = harness.sp("state", index).out
    assert any(line.startswith("  KO ") and " at 29.5" in line for line in state)
    # The Claude run holding KO trades it at the next open.
    lean = harness.events(run_of(harness, "lean"))
    traded = fills(lean, 2)[KO]
    assert Decimal(traded.data["price"]) == OPENS[opening(TICKS[1])][KO]


def test_a_past_instant_is_served_only_bars_closed_by_its_cutoff_inside_the_window(
    world: World,
) -> None:
    harness = world()
    beyond = harness.at(LATER).run("--from", "2026-10-20T00:00:00Z", "--to", "2026-10-22T13:30:00Z")
    assert beyond.code == 1
    assert "beyond universe sim's collection window" in beyond.err[0]
    assert harness.files() == {}

    # Every bar is fetched days after the tick, yet the tick is served none closed after it.
    result = harness.run(*ONE_TICK)
    assert result.code == 0, result.err
    [call] = harness.claude.calls()
    assert call["prices"] == {"AAPL": "10", "KO": "30", "MSFT": "20"}  # the 30 November closes
    served = call["price_files"]["AAPL.csv"].splitlines()
    assert served[-1].startswith(at(CLOSES[3]))
    assert not any(line.startswith(at(CLOSES[4])) for line in served)


def test_every_tick_names_the_content_ids_of_what_it_was_served(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = world()
    result = harness.at(LATER).run(*ONE_TICK)
    assert result.code == 0, result.err
    [package] = packages(result)
    ids = shown(harness, package)
    lean = run_of(harness, "lean")
    served = harness.sp("tick", "show", lean, "1").out
    start = served.index("[package] package")
    assert served[start + 1 : start + 8] == [
        f"  package: {package}",
        f"  picker: {served[start + 2].split(': ')[1]}",
        f"  price_set: {ids['price']}",
        "  repeat: 1",
        "  replay: true",
        f"  research_set: {ids['research']}",
        f"  universe: {ids['universe']}",
    ]
    picker = served[start + 2].split(": ")[1]
    assert picker.startswith("lean-")

    # The same inputs in a fresh data directory get the same IDs; an edited prompt is a
    # new picker configuration, with runs of its own.
    # A second data directory, on purpose: only the same content can give the same IDs.
    harness.data = harness.root / "fresh"
    monkeypatch.setenv("STOCKPICKER_DATA", str(harness.data))
    again = harness.run(*ONE_TICK)
    assert packages(again) == [package]
    assert shown(harness, package) == ids
    research_calls = harness.claude.research_calls()
    review_calls = harness.claude.review_calls()
    (harness.experiment / "prompt.md").write_text("Pick better.\n", encoding="utf-8")
    edited = harness.run(*ONE_TICK)
    assert edited.out[1] == "runs: 3, 1 new"
    assert edited.out[2] == "packages: 0 collected, 1 reused"
    assert harness.claude.research_calls() == research_calls
    assert harness.claude.review_calls() == review_calls
    [new] = [run for run in harness.runs() if run.startswith("lean") and run != lean]
    renamed = harness.sp("tick", "show", new, "1").out
    assert f"  picker: {picker}" not in renamed
    assert f"  package: {package}" in renamed
