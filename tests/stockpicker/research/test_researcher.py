"""The researcher's session loop: its lean launch with web tools, and its retries, against
the fake `claude` playing a ticker feed."""

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import Agent
from stockpicker.core.datadir import DataDir
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.session import Outcome, command
from stockpicker.research.products import MISSING, TICKER_PRODUCT, prompt, structure
from stockpicker.research.researcher import TOOLS, TURN_LIMITED, Attempt, Launch, attempts
from stockpicker.universe.definition import Budget
from tests.stockpicker.pickers.fake_claude import CLAIM
from tests.stockpicker.pickers.fake_claude_install import Settings, install

CUTOFF = datetime(2026, 12, 2, 13, 30, tzinfo=UTC)
WINDOW = (CUTOFF - timedelta(days=1), CUTOFF)
SUBJECT = "AAPL ticker feed"
NO_FILE = f"{TICKER_PRODUCT.output} {MISSING}"
BUDGET = Budget(searches=6, fetches=6, turns=25)


def launch(symbol: str = "AAPL", retries: int = 1, timeout: int = 20) -> Launch:
    agent = Agent("sonnet", "medium", timedelta(seconds=timeout), retries)
    task = prompt(TICKER_PRODUCT, symbol, WINDOW, ("news",), BUDGET)
    argv = command(agent.model, agent.effort, prompt=task, tools=TOOLS, max_turns=BUDGET.turns)
    return Launch(argv, TICKER_PRODUCT.output, agent)


def guard() -> CutoffGuard:
    return CutoffGuard(DataDir(Path(os.environ["STOCKPICKER_DATA"])), CUTOFF)


def run(
    symbol: str = "AAPL",
    retries: int = 1,
    halted: threading.Event | None = None,
    timeout: int = 20,
) -> list[Attempt]:
    def shape(text: str | None) -> tuple[str, ...]:
        return structure(TICKER_PRODUCT, symbol, text)

    return attempts(launch(symbol, retries, timeout), shape, halted or threading.Event(), guard())


def test_the_launch_is_lean_with_web_search_web_fetch_and_file_writing_only() -> None:
    argv = launch().argv
    allowed = ",".join(TOOLS)
    assert TOOLS == ("WebSearch", "WebFetch", "Write")
    assert argv[argv.index("--tools") + 1] == allowed
    assert argv[argv.index("--allowedTools") + 1] == allowed
    assert argv[argv.index("--model") + 1 :][:3] == ["sonnet", "--effort", "medium"]
    for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv


def test_a_session_that_writes_a_good_file_is_the_only_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    (attempt,) = run()
    assert attempt.result.outcome is Outcome.OK
    assert attempt.output is not None
    assert structure(TICKER_PRODUCT, "AAPL", attempt.output) == ()
    assert attempt.argv == launch().argv
    assert fake.researched() == [(SUBJECT, "product")]
    assert fake.calls() == []


@pytest.mark.parametrize("failure", ["crash", "bad", "binary", "linked"])
def test_a_failed_session_is_tried_again_within_the_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    install(tmp_path, monkeypatch, "ok", research=f"{SUBJECT}={failure},product")
    first, second = run()
    assert first.output is None
    assert second.output is not None
    if failure == "bad":
        assert first.problems == (
            f"{TICKER_PRODUCT.output} lacks the heading '## News', in order",
            f"{TICKER_PRODUCT.output} lacks the heading '## Company file update', in order",
        )
    elif failure == "crash":
        assert (first.result.outcome, first.problems) == (Outcome.CRASH, ())
    else:
        assert (first.result.outcome, first.problems) == (Outcome.OK, (NO_FILE,))


def test_a_session_the_turn_limit_stopped_is_a_failed_attempt_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", research=f"{SUBJECT}=turn-limit,product")
    first, second = run()
    assert (first.result.outcome, first.output) == (Outcome.TURN_LIMIT, None)
    assert first.problems == (TURN_LIMITED,)
    assert second.output is not None
    assert [c["behaviour"] for c in fake.research_calls()] == ["turn-limit", "product"]
    argv = launch().argv
    assert argv[argv.index("--max-turns") + 1] == "25"


def test_a_session_past_its_timeout_is_killed_and_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "ok", research=f"{SUBJECT}=hang,product")
    first, second = run(timeout=1)
    assert (first.result.outcome, first.result.exit, first.output) == (Outcome.TIMEOUT, None, None)
    assert second.output is not None


def test_retries_run_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, monkeypatch, "ok", research=f"{SUBJECT}=crash")
    found = run(retries=2)
    assert [a.result.outcome for a in found] == [Outcome.CRASH] * 3
    assert all(a.output is None for a in found)


def test_the_usage_limit_halts_every_researcher_without_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", research=f"{SUBJECT}=usage-limit")
    halted = threading.Event()
    (attempt,) = run(retries=3, halted=halted)
    assert attempt.result.outcome is Outcome.USAGE_LIMIT
    assert halted.is_set()
    assert run("MSFT", halted=halted) == []
    assert fake.researched() == [(SUBJECT, "usage-limit")]


def test_claude_cutoff_claim_quota_stops_the_attempt_and_allows_a_later_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(claim="usage-limit"))
    halted = threading.Event()
    (stopped,) = run(halted=halted)
    assert stopped.result.outcome is Outcome.USAGE_LIMIT
    assert stopped.result.refusal is None
    assert stopped.output is None
    assert halted.is_set()
    assert fake.claims() == ["claude-sonnet-5-5"]

    monkeypatch.setenv(CLAIM, "2026-06")
    (resumed,) = run()
    assert resumed.result.outcome is Outcome.OK
    assert resumed.output is not None
    assert fake.claims() == ["claude-sonnet-5-5"] * 2


def test_a_refused_session_stops_with_no_retry_and_no_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(model="claude-unknown-1"))
    halted = threading.Event()
    (attempt,) = run(retries=3, halted=halted)
    result = attempt.result
    assert (result.outcome, result.model, attempt.output) == (
        Outcome.REFUSED,
        "claude-unknown-1",
        None,
    )
    assert result.refusal == "the model claude-unknown-1 is not in the cutoff table"
    assert not halted.is_set()
    assert fake.researched() == [(SUBJECT, "product")]
