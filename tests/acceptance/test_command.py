"""Acceptance: `sp run` does everything due in one call, and `sp report` reads one results
table. On the fake source, the fake `claude` and a fake clock."""

from __future__ import annotations

from datetime import timedelta

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from stockpicker.report.results import results_index
from tests.acceptance.conftest import World
from tests.acceptance.world import at
from tests.stockpicker.cli.run_harness import (
    AFTER_CUTOFF,
    AFTER_OPEN,
    BEFORE_CUTOFF,
    LATER,
    OPEN,
    REPLAY,
    Setup,
)
from tests.stockpicker.runner.simulated import PICKER, TICKS

THREE = PICKER.replace("repeats = 1", "repeats = 3")
QUERY = (
    "SELECT experiment, run, repeat, mode, instant, universe_id, price_set_id, research_set_id,"
    " picker_id, value, return_since_start, tokens, status FROM results"
)


def test_one_call_does_what_is_due_a_repeat_does_nothing_and_an_interruption_resumes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = world()
    early = harness.at(BEFORE_CUTOFF).run()
    assert early.out[1:3] == [
        "runs: 3, 3 new",
        "capture: 3 symbols, wrote 12 bars and 0 corporate actions",
    ]
    decided = harness.at(AFTER_CUTOFF).run()
    assert decided.out[2].startswith("packages: 1 collected, 0 reused")
    assert decided.out[-1] == (
        f"tick {at(TICKS[0])}: 3 runs, 3 decided, not yet filled, fills at the open, {at(OPEN)}"
    )
    filled = harness.at(AFTER_OPEN).run()
    assert filled.out[-1] == f"tick {at(TICKS[0])}: 3 runs, 3 filled, 9 fills, 0 rejected orders"
    files, sessions = harness.files(), harness.sessions()
    again = harness.at(AFTER_OPEN + timedelta(minutes=5)).run()
    assert (again.code, again.out[-1]) == (0, "nothing to do")
    assert (harness.files(), harness.sessions()) == (files, sessions)

    # A past range, its process killed after a fill, resumes without deciding twice.
    record = Ledger.record
    crashing = {"on": True}

    def crash_after_a_fill(ledger: Ledger, event: Event) -> bool:
        written = record(ledger, event)
        if crashing["on"] and event.tick == 2 and event.kind == "fill":
            raise RuntimeError("the process died")
        return written

    monkeypatch.setattr(Ledger, "record", crash_after_a_fill)
    with pytest.raises(RuntimeError, match="the process died"):
        harness.at(LATER).run(*REPLAY)
    crashing["on"] = False
    resumed = harness.run(*REPLAY)
    assert resumed.code == 0, resumed.err
    assert resumed.out[1] == "runs: 3, 0 new"
    assert harness.sessions()[0] == 1 + 3  # the live tick, then each replayed tick once
    files, sessions = harness.files(), harness.sessions()
    assert harness.run(*REPLAY).out[2:] == ["packages: 0 collected, 3 reused", "nothing to do"]
    assert (harness.files(), harness.sessions()) == (files, sessions)


def test_results_are_one_table_the_report_spreads_repeats_beside_baselines_by_mode(
    world: World,
) -> None:
    harness = world(Setup(pickers=THREE, plan="ok,reject,silent"))
    replay = harness.at(LATER).run(*REPLAY)
    assert replay.code == 0, replay.err

    with results_index(DataDir(harness.data)) as connection:
        rows = connection.execute(QUERY).fetchall()
    assert len(rows) == 5 * 3  # five runs, three ticks each
    assert {row[3] for row in rows} == {"replay"}
    assert all(all(row[5:9]) for row in rows)  # the four IDs
    assert all(None not in (row[9], row[10], row[11]) for row in rows)  # value, return, tokens
    assert any(row[11] > 0 for row in rows)  # the Claude runs' sessions
    assert sorted({(row[8].split("-")[0], row[2]) for row in rows}) == [
        ("index", 1),
        ("lean", 1),
        ("lean", 2),
        ("lean", 3),
        ("random", 1),
    ]

    report = harness.sp("report").out
    header, lean, index, random = report[1:5]
    assert header.split() == [
        "experiment",
        "picker_id",
        "mode",
        "role",
        "runs",
        "lowest",
        "median",
        "highest",
        "tokens",
    ]
    _, picker, mode, role, runs, lowest, _, highest, _ = lean.split()
    assert (mode, role, runs) == ("replay", "picker", "3")
    assert lowest != highest  # the repeats decided differently
    assert [index.split()[2:4], random.split()[2:4]] == [["replay", "baseline"]] * 2
    assert any(line.startswith("  runs: ") and "(claude, replay)" in line for line in report)

    by_repeat = harness.sp("report", "--by", "picker_id,repeat", "--where", f"picker_id={picker}")
    assert [line.split()[:3] for line in by_repeat.out[2:5]] == [
        [picker, str(n), "replay"] for n in (1, 2, 3)
    ]

    # Live runs of the same configuration get rows of their own.
    newest = TICKS[5]
    harness.at(newest - timedelta(minutes=30)).run()
    harness.at(newest + timedelta(minutes=1)).run()
    modes = harness.sp("report", "--by", "picker_id", "--where", f"picker_id={picker}").out
    assert sorted(line.split()[1] for line in modes[2:4]) == ["live", "replay"]
