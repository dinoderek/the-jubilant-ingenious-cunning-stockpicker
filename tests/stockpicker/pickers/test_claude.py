"""The Claude picker against the fake `claude`, through the tick runner; and its validator."""

import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.broker.rules import rules_for
from stockpicker.collector.inputs import load_inputs
from stockpicker.core.config import load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.tomltable import ConfigError
from stockpicker.core.types import PriceSnapshot, Symbol, TargetWeightOrder
from stockpicker.ledger.events import FILL, Event
from stockpicker.ledger.filed import read_transcript
from stockpicker.pickers.briefing import Position
from stockpicker.pickers.interface import PickerSetup
from stockpicker.pickers.model_picker import MISSING, ModelPicker, check_shape, validate
from stockpicker.pickers.registry import build_picker
from stockpicker.pickers.session import FILE_TOOLS, command
from stockpicker.runner.briefing import package_briefing
from stockpicker.runner.tick import TickResult
from tests.stockpicker.collector.test_inputs import PORTFOLIO, made, run
from tests.stockpicker.pickers.fake_claude_install import Settings, install
from tests.stockpicker.pickers.fake_events import USAGE
from tests.stockpicker.pickers.test_baselines import NOW, PRICES, REPO, briefing
from tests.stockpicker.runner.simulated import NO_BASELINES, PICKER, Simulation, write_experiment

FAKE_TOKENS = {"input": 120, "output": 30, "cache_creation": 400, "cache_read": 900}


def simulate(tmp_path: Path, data_dir: Path, timeout: str = "20m", retries: int = 2) -> Simulation:
    picker = PICKER.replace('timeout = "20m"', f'timeout = "{timeout}"')
    picker = picker.replace("retries = 2", f"retries = {retries}")
    directory = write_experiment(tmp_path / "experiments", pickers=picker, baselines=NO_BASELINES)
    return Simulation(tmp_path, data_dir, directory)


def step(sim: Simulation) -> TickResult:
    (result,) = sim.step()
    return result


def event(sim: Simulation, tick: int, step_name: str) -> Event:
    return next(e for e in sim.events(sim.runs[0], tick) if e.step == step_name)


def session(sim: Simulation, tick: int = 1) -> dict[str, Any]:
    return dict(event(sim, tick, "session").data)


def summaries(sim: Simulation, tick: int = 1) -> list[tuple[str, str]]:
    return [(s["purpose"], s["outcome"]) for s in session(sim, tick)["sessions"]]


def fills(sim: Simulation, tick: int = 1) -> int:
    return sum(e.kind == FILL for e in sim.events(sim.runs[0], tick))


def test_a_session_that_writes_valid_orders_fills_them_and_is_recorded(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    result = step(sim)
    assert (result.error, result.fills, result.rejections) == (None, 3, 0)
    orders = event(sim, 1, "orders").data
    assert [o["weight"] for o in orders["orders"]] == ["0.3333"] * 3
    assert orders["notes"] == "fake notes at tick 1\n"
    recorded = session(sim)
    assert {k: v for k, v in recorded.items() if k != "sessions"} == {
        "outcome": "orders",
        "attempts": 1,
        "duration_ms": recorded["sessions"][0]["duration_ms"],
        "tokens": FAKE_TOKENS,
        "problems": [],
    }
    (only,) = recorded["sessions"]
    assert {k: only[k] for k in ("purpose", "model", "outcome", "exit", "tokens")} == {
        "purpose": "decide",
        "model": "claude-sonnet-5-5",
        "outcome": "ok",
        "exit": 0,
        "tokens": FAKE_TOKENS,
    }
    transcript = read_transcript(sim.data, only["transcript"])
    assert (transcript["run"], transcript["tick"], transcript["session"]) == (sim.runs[0], 1, 1)
    assert transcript["events"][0] == {
        "type": "system",
        "subtype": "init",
        "tools": list(FILE_TOOLS),
        "mcp_servers": [],
        "model": "claude-sonnet-5-5",
    }
    assert transcript["refusal"] is None
    assert transcript["events"][-1]["usage"] == USAGE
    (call,) = fake.calls()
    assert call["argv"] == command("sonnet", "medium")[1:]
    assert transcript["argv"] == command("sonnet", "medium")


def test_the_session_runs_in_a_fresh_workspace_outside_the_repo_and_data(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    step(sim)
    step(sim)
    first, second = fake.calls()
    assert first["files"] == [
        "CLAUDE.md",
        "briefing.json",
        "notes.md",
        "prices/",
        "prices/AAPL.csv",
        "prices/KO.csv",
        "prices/MSFT.csv",
        "prices/summary.csv",
        "research/",
        "research/AAPL-feed-20261201T133000Z.md",
        "research/AAPL.md",
        "research/KO-feed-20261201T133000Z.md",
        "research/KO.md",
        "research/MSFT-feed-20261201T133000Z.md",
        "research/MSFT.md",
        "research/contents.md",
        "research/market-20261201T133000Z.md",
    ]
    assert first["CLAUDE.md"].endswith("Pick well.\n")
    assert first["cwd"] != second["cwd"]
    for call in (first, second):
        where = Path(call["cwd"])
        assert not where.exists()
        assert not where.is_relative_to(REPO)
        assert not where.is_relative_to(data_dir)
    # The notes the first tick's session wrote are the second's notes.md.
    assert (first["notes.md"], second["notes.md"]) == ("", "fake notes at tick 1\n")


def test_invalid_orders_get_one_repair_session(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "invalid,ok")
    sim = simulate(tmp_path, data_dir)
    assert step(sim).fills == 3
    recorded = session(sim)
    assert summaries(sim) == [("decide", "ok"), ("repair", "ok")]
    assert (recorded["outcome"], recorded["attempts"]) == ("orders", 2)
    assert recorded["tokens"] == {k: 2 * v for k, v in FAKE_TOKENS.items()}
    problems = recorded["problems"]
    assert "orders[0].weight: expected a finite number, got 'lots'" in problems
    repair = fake.calls()[1]
    assert "orders.json" in repair["files"]
    assert "## Fix your orders" in repair["CLAUDE.md"]
    assert all(f"- {problem}" in repair["CLAUDE.md"] for problem in problems)


@pytest.mark.parametrize(
    ("plan", "problem"),
    [
        ("silent,silent,ok", MISSING),
        # A repair that leaves the rejected file as it was.
        ("invalid,silent,ok", "orders[0].weight: expected a finite number, got 'lots'"),
    ],
)
def test_orders_still_invalid_after_the_repair_hold_the_run(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, plan: str, problem: str
) -> None:
    fake = install(tmp_path, monkeypatch, plan)
    sim = simulate(tmp_path, data_dir)
    result = step(sim)
    assert result.fills == 0
    assert result.error is not None
    assert result.error.startswith("orders.json still invalid after a repair: ")
    assert problem in result.error
    assert fake.behaviours() == plan.split(",")[:2]
    assert session(sim)["outcome"] == "invalid"
    assert event(sim, 1, "orders").data["orders"] == []


def test_orders_the_broker_refuses_are_repaired_once_then_left_to_the_broker(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "reject")
    sim = simulate(tmp_path, data_dir)
    result = step(sim)
    assert (result.error, result.fills, result.rejections) == (None, 0, 1)
    recorded = session(sim)
    assert (recorded["outcome"], summaries(sim)) == (
        "orders",
        [("decide", "ok"), ("repair", "ok")],
    )
    (problem,) = recorded["problems"]
    assert problem.startswith("AAPL: ")
    assert "0.5" in problem


def test_a_crash_is_retried_up_to_the_bound_then_holds(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "crash")
    sim = simulate(tmp_path, data_dir, retries=2)
    result = step(sim)
    assert (result.fills, result.error) == (0, "no decide session finished in 3 attempts")
    assert fake.behaviours() == ["crash"] * 3
    recorded = session(sim)
    assert (recorded["outcome"], recorded["attempts"]) == ("failed", 3)
    assert {s["exit"] for s in recorded["sessions"]} == {3}
    transcript = read_transcript(sim.data, recorded["sessions"][0]["transcript"])
    assert transcript["stderr"] == "fake claude: boom\n"
    assert transcript["outcome"] == "crash"


def test_a_crash_then_a_finished_session_decides(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "crash,ok")
    sim = simulate(tmp_path, data_dir)
    assert step(sim).fills == 3
    assert summaries(sim) == [("decide", "crash"), ("decide", "ok")]


def gone(pid: int, within: float = 10.0) -> bool:
    """Whether the process has exited (or is a zombie), waiting up to `within` seconds for
    the kill to land."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            with Path(f"/proc/{pid}/stat").open(encoding="utf-8") as handle:
                if handle.read().rsplit(")", 1)[1].split()[0] in {"Z", "X"}:
                    return True
        except FileNotFoundError:
            return True
        time.sleep(0.01)
    return False


def test_a_hung_session_is_killed_with_its_process_group_and_retried(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "hang,ok")
    sim = simulate(tmp_path, data_dir, timeout="1s", retries=1)
    assert step(sim).fills == 3
    assert summaries(sim) == [("decide", "timeout"), ("decide", "ok")]
    killed = session(sim)["sessions"][0]
    assert killed["exit"] is None
    assert gone(fake.grandchild())
    # What the session said before it hung is kept.
    transcript = read_transcript(sim.data, killed["transcript"])
    assert transcript["events"][0]["subtype"] == "init"


def test_the_usage_limit_holds_the_run_without_a_retry(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "usage-limit,ok")
    sim = simulate(tmp_path, data_dir)
    result = step(sim)
    assert (result.fills, result.error) == (
        0,
        "the Claude usage limit is reached; held without a retry",
    )
    assert fake.behaviours() == ["usage-limit"]
    assert (session(sim)["outcome"], summaries(sim)) == (
        "usage-limit",
        [("decide", "usage-limit")],
    )
    # The next tick asks again.
    assert step(sim).fills == 3


REFUSED_ALIAS = (
    "refused by the cutoff guard, held without a retry: the model sonnet is not in the cutoff table"
)


def test_a_refused_session_holds_the_run_without_a_retry_and_records_no_orders(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The table is looked up by the ID the session reports, never the config's alias:
    # a CLI that reported the alias itself would be refused.
    install(tmp_path, monkeypatch, "ok", settings=Settings(model="sonnet"))
    sim = simulate(tmp_path, data_dir)
    result = step(sim)
    assert (result.fills, result.error) == (0, REFUSED_ALIAS)
    orders = event(sim, 1, "orders").data
    assert (orders["orders"], orders["error"]) == ([], REFUSED_ALIAS)
    recorded = session(sim)
    assert (recorded["outcome"], recorded["attempts"]) == ("refused", 1)
    (only,) = recorded["sessions"]
    assert (only["model"], only["outcome"]) == ("sonnet", "refused")
    transcript = read_transcript(sim.data, only["transcript"])
    assert transcript["refusal"] == "the model sonnet is not in the cutoff table"
    assert step(sim).error == REFUSED_ALIAS


def test_a_model_claiming_a_later_cutoff_is_refused_and_asked_only_once(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(claim="My cutoff is 2026-07."))
    sim = simulate(tmp_path, data_dir)
    first, second = step(sim), step(sim)
    claimed = (
        "refused by the cutoff guard, held without a retry: the model claude-sonnet-5-5"
        " claims a cutoff of 2026-07, later than its published 2026-06; refused at "
    )
    for tick, result in enumerate((first, second), start=1):
        now = event(sim, tick, "briefing").data["now"]
        assert result.error == claimed + now
    assert fake.claims() == ["claude-sonnet-5-5"]
    assert fake.behaviours() == ["ok", "ok"]


def test_a_missing_cli_counts_as_a_crash(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    sim = simulate(tmp_path, data_dir, retries=0)
    result = step(sim)
    assert result.error == "no decide session finished in 1 attempts"
    (only,) = session(sim)["sessions"]
    assert (only["outcome"], only["exit"]) == ("crash", None)
    assert read_transcript(sim.data, only["transcript"])["stderr"].startswith("not started: ")


AAPL, MSFT = Symbol("AAPL"), Symbol("MSFT")
RULES = rules_for(
    (AAPL, MSFT, Symbol("KO"), Symbol("GS")),
    load_experiment(REPO / "experiments" / "mvp").portfolio,
)


def test_validate_accepts_good_orders() -> None:
    text = '{"orders": [{"symbol": "AAPL", "weight": "0.2", "reason": "cheap"}]}'
    assert validate(text, briefing(), PRICES, RULES) == (
        (TargetWeightOrder(AAPL, Decimal("0.2"), "cheap"),),
        (),
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (None, "orders.json is missing"),
        ("{", "not valid JSON: Expecting property name enclosed in double quotes at line 1"),
        ("[]", 'expected an object with one key, "orders"'),
        ('{"orders": {}}', "orders: expected a list"),
        ('{"orders": [1]}', "orders[0]: expected an object with symbol, weight and reason"),
        (
            '{"orders": [{"symbol": "aapl", "weight": 0.1, "reason": "x"}]}',
            "orders[0].symbol: expected a ticker symbol, got 'aapl'",
        ),
        (
            '{"orders": [{"symbol": "AAPL", "weight": 0.1, "reason": " "}]}',
            "orders[0].reason: expected non-empty text",
        ),
    ],
)
def test_validate_names_each_bad_shape(text: str | None, problem: str) -> None:
    orders, problems = validate(text, briefing(), PRICES, RULES)
    assert (orders, problems) == ((), (problem,))
    assert check_shape(text) == ((), (problem,))


def test_validate_names_each_order_the_broker_would_refuse() -> None:
    held = Position(MSFT, Decimal(10), Decimal(400), Decimal(4000), Decimal("0.04"))
    unpriced = PriceSnapshot(NOW, {s: p for s, p in PRICES.prices.items() if s != Symbol("KO")})
    text = (
        '{"orders": [{"symbol": "AAPL", "weight": 0.3, "reason": "a"},'
        ' {"symbol": "KO", "weight": 0.1, "reason": "b"},'
        ' {"symbol": "NVDA", "weight": 0.1, "reason": "c"},'
        ' {"symbol": "MSFT", "weight": 0, "reason": "d"}]}'
    )
    orders, problems = validate(text, briefing(positions=(held,)), unpriced, RULES)
    assert len(orders) == 4
    assert [p.split(":")[0] for p in problems] == ["AAPL", "KO", "NVDA"]


def test_the_claude_kind_takes_no_settings_of_its_own_and_needs_an_agent(tmp_path: Path) -> None:
    config = load_experiment(REPO / "experiments" / "mvp")
    spec = replace(config.pickers[0], settings={"temperature": 1})
    with pytest.raises(ConfigError, match=r"pickers\.mvp\.temperature: unknown key"):
        build_picker(PickerSetup("r", spec, config.portfolio, DataDir(tmp_path)))
    with pytest.raises(ConfigError, match=r"pickers\.mvp\.kind: a claude picker needs a model"):
        build_picker(
            PickerSetup(
                "r", replace(spec, settings={}, agent=None), config.portfolio, DataDir(tmp_path)
            )
        )
    built = build_picker(PickerSetup("r", config.pickers[0], config.portfolio, DataDir(tmp_path)))
    assert isinstance(built, ModelPicker)


def test_a_session_on_a_package_built_workspace_writes_orders_for_the_run_s_universe(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    data = DataDir(data_dir)
    inputs = load_inputs(data, made(data))
    given = package_briefing(inputs, run("picker"), PORTFOLIO)
    config = load_experiment(REPO / "experiments" / "mvp")
    picked = build_picker(PickerSetup("picker", config.pickers[0], config.portfolio, data))

    decision = picked.decide(given, inputs.prices, "", inputs.research)

    assert {o.symbol for o in decision.orders} == {Symbol("AAPL"), Symbol("MSFT")}
    assert decision.session is not None
    assert decision.session["outcome"] == "orders"
    (call,) = fake.calls()
    assert call["prices"] == {"AAPL": "104.25", "GS": "304.25", "MSFT": "204.25"}
    assert "prices/GS.csv" in call["files"]
    assert not [name for name in call["files"] if "KO" in name]
    assert "research/contents.md" in call["files"]
    assert "fill at the next market open" in call["CLAUDE.md"]


def test_an_order_outside_the_briefing_s_universe_is_caught_by_the_dry_run(
    tmp_path: Path, data_dir: Path
) -> None:
    data = DataDir(data_dir)
    inputs = load_inputs(data, made(data))
    given = package_briefing(inputs, run("picker"), PORTFOLIO)
    rules = rules_for(given.constraints.universe, PORTFOLIO)
    text = '{"orders": [{"symbol": "GS", "weight": "0.1", "reason": "x"}]}'
    _, problems = validate(text, given, inputs.prices, rules)
    assert problems == ("GS: GS is not in the experiment's universe",)
