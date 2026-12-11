"""Codex picker decisions on saved packages, through a fake Codex subprocess."""

import json
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import FILL, Event
from stockpicker.ledger.filed import read_transcript
from stockpicker.pickers.session import tokens
from stockpicker.research.toolcalls import tool_calls
from tests.stockpicker.cli.run_harness import (
    AFTER_CUTOFF,
    AFTER_OPEN,
    BEFORE_CUTOFF,
    Harness,
    Setup,
)
from tests.stockpicker.pickers.fake_codex_install import install_codex
from tests.stockpicker.runner.simulated import (
    AAPL,
    CODEX_PICKER,
    HOUR,
    NO_BASELINES,
    OPENS,
    PICKER,
    TICKS,
    Simulation,
    write_experiment,
)


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = install_codex(tmp_path / "fake-codex", monkeypatch, "picker")
    (root / "claim-answer").write_text("2026-05", encoding="utf-8")
    return root


def plan(cli: Path, attempts: str) -> None:
    (cli / "picker-plan").write_text(attempts, encoding="utf-8")


def simulate(tmp_path: Path, data: Path, timeout: str = "65s") -> Simulation:
    directory = write_experiment(
        tmp_path / "experiments",
        pickers=CODEX_PICKER.replace('timeout = "65s"', f'timeout = "{timeout}"'),
        baselines=NO_BASELINES,
    )
    return Simulation(tmp_path, data, directory)


def event(events: list[Event], step: str, tick: int = 1) -> Mapping[str, Any]:
    return next(e.data for e in events if e.tick == tick and e.step == step)


def calls(cli: Path, method: str) -> list[dict[str, Any]]:
    messages = [
        json.loads(line)
        for line in (cli / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return [m["params"] for m in messages if m.get("method") == method]


def test_sp_runs_both_backends_on_the_same_package_and_fills_at_the_open(
    cli: Path,
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan(cli, "ok")
    harness = Harness(
        tmp_path,
        data_dir,
        monkeypatch,
        capsys,
        Setup(pickers=PICKER + CODEX_PICKER, baselines=NO_BASELINES),
    )
    assert harness.at(BEFORE_CUTOFF).run().code == 0
    assert harness.at(AFTER_CUTOFF).run().code == 0
    assert harness.at(AFTER_OPEN).run().code == 0
    codex, claude = [harness.events(r) for r in harness.runs()]
    assert (codex[0].data["kind"], claude[0].data["kind"]) == ("codex", "claude")
    for field in ("package", "universe", "price_set", "research_set"):
        assert event(codex, "package")[field] == event(claude, "package")[field]
    (fill,) = [e for e in codex if e.kind == FILL]
    assert fill.data["symbol"] == "AAPL"
    assert Decimal(fill.data["price"]) == OPENS[TICKS[0] + HOUR][AAPL]
    (session,) = event(codex, "session")["sessions"]
    assert session["purpose"] == "decide"
    assert session["outcome"] == "ok"
    assert session["requested_model"] == session["model"] == "gpt-6-luna"
    assert session["requested_effort"] == session["reported_effort"] == "low"
    assert session["tokens"] == {
        "input": 510,
        "output": 12,
        "cache_creation": None,
        "cache_read": 690,
    }
    transcript = read_transcript(DataDir(data_dir), session["transcript"])
    assert transcript["tokens"] == session["tokens"]
    raw = next(
        event["params"]["tokenUsage"]["total"]
        for event in transcript["events"]
        if event.get("method") == "thread/tokenUsage/updated"
    )
    assert sum(count for count in session["tokens"].values() if count is not None) == (
        raw["inputTokens"] + raw["outputTokens"]
    )
    (old_session,) = event(claude, "session")["sessions"]
    old_transcript = read_transcript(DataDir(data_dir), old_session["transcript"])
    assert old_session["tokens"] == tokens(old_transcript["events"]).to_data()
    assert {c.input["path"] for c in tool_calls(transcript["events"]) if c.name == "Read"} == {
        "briefing.json",
        "notes.md",
        "prices/summary.csv",
        "research/contents.md",
    }
    assert event(codex, "orders")["notes"] == "ok notes\n"
    report = harness.sp("report", "sim")
    assert report.code == 0, report.err
    usage = [line.split() for line in report.out if "510" in line.split()]
    assert [row[-5:] for row in usage] == [["1", "510", "12", "-", "690"]] * 2
    assert "  - means unavailable. Totals sum reported counts." in report.out
    assert harness.at(AFTER_OPEN).run().out[-1] == "nothing to do"
    assert len(calls(cli, "turn/start")) == 2  # one claim and one decision


@pytest.mark.parametrize("repair", ["ok", "bad-shape", "no-orders"])
def test_bad_orders_get_one_fresh_repair_with_the_original_problem(
    cli: Path, tmp_path: Path, data_dir: Path, repair: str
) -> None:
    plan(cli, f"invalid,{repair}")
    sim = simulate(tmp_path, data_dir)
    (result,) = sim.step()
    events = sim.events(sim.runs[0])
    recorded = event(events, "session")
    assert [s["purpose"] for s in recorded["sessions"]] == ["decide", "repair"]
    assert len(recorded["problems"]) == 1
    assert recorded["problems"][0].startswith("AAPL:")
    _, decide, fix = calls(cli, "turn/start")
    assert "## Fix your orders" not in decide["input"][0]["text"]
    assert f"- {recorded['problems'][0]}" in fix["input"][0]["text"]
    decision_threads = [
        t for t in calls(cli, "thread/start") if "Workspace protocol" in t["baseInstructions"]
    ]
    first, second = decision_threads
    assert first["cwd"] != second["cwd"]
    assert first["baseInstructions"] == second["baseInstructions"]
    transcript = read_transcript(sim.data, recorded["sessions"][1]["transcript"])
    reads = {
        c.input["path"]: c.result for c in tool_calls(transcript["events"]) if c.name == "Read"
    }
    rejected = reads["orders.json"]
    assert rejected is not None
    assert json.loads(rejected)["orders"][0]["weight"] == "0.9"
    assert reads["notes.md"] == "invalid notes\n"
    assert result.fills == (1 if repair == "ok" else 0)
    assert recorded["outcome"] == ("orders" if repair == "ok" else "invalid")
    assert event(events, "orders")["notes"] == ("ok notes\n" if repair == "ok" else "")


@pytest.mark.parametrize(
    ("attempts", "outcomes", "hold"),
    [
        ("crash,crash,crash", ["crash"] * 3, "failed"),
        ("timeout,ok", ["timeout", "ok"], "orders"),
        ("limit", ["usage-limit"], "usage-limit"),
        ("turn-limit", ["turn-limit"], "failed"),
        ("refuse", ["refused"], "refused"),
    ],
)
def test_only_crashes_and_timeouts_retry_and_failed_writes_never_escape(
    cli: Path, data_dir: Path, attempts: str, outcomes: list[str], hold: str
) -> None:
    plan(cli, f"ok,{attempts}")
    sim = simulate(cli.parent, data_dir, timeout="3s")
    sim.step()
    (result,) = sim.step()
    events = sim.events(sim.runs[0])
    recorded = event(events, "session", tick=2)
    assert [s["outcome"] for s in recorded["sessions"]] == outcomes
    assert recorded["outcome"] == hold
    assert (result.error is None) == (hold == "orders")
    assert event(events, "orders", tick=2)["notes"] == "ok notes\n"
    for session in recorded["sessions"]:
        transcript = read_transcript(sim.data, session["transcript"])
        (notes,) = [
            call.result
            for call in tool_calls(transcript["events"])
            if call.name == "Read" and call.input["path"] == "notes.md"
        ]
        assert notes == "ok notes\n"


def test_a_crashed_repair_does_not_launch_a_second_repair(
    cli: Path, tmp_path: Path, data_dir: Path
) -> None:
    plan(cli, "ok,invalid,crash,ok")
    sim = simulate(tmp_path, data_dir)
    sim.step()
    (result,) = sim.step()
    assert result.error == "no repair session finished in 1 attempts"
    assert result.fills == 0
    events = sim.events(sim.runs[0])
    recorded = event(events, "session", tick=2)
    assert [(s["purpose"], s["outcome"]) for s in recorded["sessions"]] == [
        ("decide", "ok"),
        ("repair", "crash"),
    ]
    assert event(events, "orders", tick=2)["notes"] == "ok notes\n"


def test_missing_usage_on_one_attempt_keeps_other_attempts_observed_counts(
    cli: Path, tmp_path: Path, data_dir: Path
) -> None:
    plan(cli, "early-crash,ok")
    sim = simulate(tmp_path, data_dir)
    (result,) = sim.step()
    assert result.fills == 1
    recorded = event(sim.events(sim.runs[0]), "session")
    failed, completed = recorded["sessions"]
    assert failed["outcome"] == "crash"
    assert all(count is None for count in failed["tokens"].values())
    assert (
        recorded["tokens"]
        == completed["tokens"]
        == {
            "input": 510,
            "output": 12,
            "cache_creation": None,
            "cache_read": 690,
        }
    )


def test_two_picker_ticks_share_the_prompt_and_tools_but_read_fresh_data(
    cli: Path, tmp_path: Path, data_dir: Path
) -> None:
    plan(cli, "ok,ok")
    sim = simulate(tmp_path, data_dir)
    sim.step()
    sim.step()
    first, second = [t for t in calls(cli, "thread/start") if t["dynamicTools"]]
    assert first["ephemeral"]
    assert second["ephemeral"]
    assert first["cwd"] != second["cwd"]
    assert first["baseInstructions"] == second["baseInstructions"]
    assert first["dynamicTools"] == second["dynamicTools"]
    _, initial, later = calls(cli, "turn/start")
    assert initial["input"] == later["input"]
    events = sim.events(sim.runs[0])
    for tick in (1, 2):
        (summary,) = event(events, "session", tick)["sessions"]
        transcript = read_transcript(sim.data, summary["transcript"])
        (briefing,) = [
            call.result
            for call in tool_calls(transcript["events"])
            if call.input.get("path") == "briefing.json"
        ]
        assert briefing is not None
        assert json.loads(briefing)["tick"] == tick
