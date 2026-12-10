"""Run the production Codex adapter through actual stdio pipes with a fake CLI."""

import fcntl
import json
import os
import signal
import sys
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.pickers import codex_launch
from stockpicker.pickers.codex import CodexRequest, run_codex
from stockpicker.pickers.codex_tools import WRITE, Files, Role
from stockpicker.pickers.cutoff import (
    CLAIM_PROMPT,
    CODEX,
    CutoffGuard,
    CutoffTable,
    Published,
    cached_claim,
)
from stockpicker.pickers.session import Outcome, Tokens
from stockpicker.research.toolcalls import tool_calls

FAKE = Path(__file__).with_name("fake_codex.py")
REQUEST = CodexRequest("fixture", "low", Role.PICKER, "stable instructions", "private work prompt")
TIMEOUT = timedelta(seconds=15)


def allow(model: str) -> None:
    assert model == REQUEST.model


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return tmp_path / "workspace"


@pytest.fixture
def cli(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workspace.mkdir()
    binary = tmp_path / "codex"
    binary.write_bytes(f"#!{sys.executable}\n".encode() + FAKE.read_bytes())
    binary.chmod(0o700)
    monkeypatch.setattr(codex_launch, "BINARY", str(binary))
    monkeypatch.setenv("OPENAI_API_KEY", "never passed to subprocess")
    (tmp_path / "scenario").write_text("success", encoding="utf-8")
    return tmp_path


def scenario(cli: Path, name: str) -> None:
    (cli / "scenario").write_text(name, encoding="utf-8")


def requests(cli: Path) -> list[dict[str, Any]]:
    log = cli / "requests.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_codex_guards_before_work_and_preserves_interleaved_tool_calls(
    cli: Path, workspace: Path
) -> None:
    def guard(model: str) -> None:
        allow(model)
        assert [msg.get("method") for msg in requests(cli)][-2:] == [
            "thread/start",
            "mcpServerStatus/list",
        ]

    result = run_codex(REQUEST, workspace, TIMEOUT, guard)
    assert result.outcome is Outcome.OK, result.stderr
    assert result.files == {"output.txt": "staged"}
    assert list(workspace.iterdir()) == []
    assert result.answer == "assistant text"
    assert result.model == result.requested_model == "fixture"
    assert result.reported_effort == result.requested_effort == "low"
    assert result.tokens == Tokens(510, 12, None, 690)
    assert "private account marker" not in json.dumps(result.events)
    assert any(e.get("id") == 2 and e.get("method") == "item/tool/call" for e in result.events)
    sent = requests(cli)
    thread = next(e["params"] for e in sent if e.get("method") == "thread/start")
    turn = next(e["params"] for e in sent if e.get("method") == "turn/start")
    assert thread["cwd"] != str(workspace)
    assert thread["baseInstructions"] == "stable instructions"
    assert turn["input"][0]["text"] == "private work prompt"
    calls = tool_calls(result.events)
    assert [(c.id, c.name, c.result, c.error) for c in calls] == [
        ("write-first", "Write", "written", False),
        ("read-back", "Read", "staged", False),
    ]


@pytest.mark.parametrize(
    ("name", "outcome", "work_started"),
    [
        ("startup", Outcome.CRASH, False),
        ("bad-inventory", Outcome.CRASH, False),
        ("bad-controls", Outcome.CRASH, False),
        ("no-quota", Outcome.USAGE_LIMIT, False),
        ("model-mismatch", Outcome.REFUSED, False),
        ("malformed", Outcome.CRASH, True),
        ("truncated", Outcome.CRASH, True),
        ("missing-items", Outcome.CRASH, True),
        ("unfinished-item", Outcome.CRASH, True),
        ("bad-text", Outcome.CRASH, True),
        ("no-followup", Outcome.CRASH, True),
        ("missing-dispatch", Outcome.CRASH, True),
        ("missing-receipt", Outcome.CRASH, True),
        ("missing-receipt-text", Outcome.CRASH, True),
        ("mismatched-receipt", Outcome.CRASH, True),
        ("mismatched-dispatch", Outcome.CRASH, True),
        ("unscoped-response", Outcome.CRASH, True),
        ("stale-followup", Outcome.CRASH, True),
        ("limit", Outcome.USAGE_LIMIT, True),
        ("reroute", Outcome.REFUSED, True),
    ],
)
def test_failed_attempts_leave_no_output(
    cli: Path, workspace: Path, name: str, outcome: Outcome, work_started: bool
) -> None:
    scenario(cli, name)
    result = run_codex(REQUEST, workspace, TIMEOUT, allow)
    assert result.outcome is outcome, result.stderr
    assert (result.files, result.answer, list(workspace.iterdir())) == ({}, None, [])
    assert work_started == any(e.get("method") == "item/tool/call" for e in result.events)
    if name in {"malformed", "truncated"}:
        assert "unparsed" in result.events[-1]
    if outcome is Outcome.REFUSED:
        assert (result.model, result.requested_model) == ("other", "fixture")


def test_a_guard_refusal_never_sends_the_work_prompt(cli: Path, workspace: Path) -> None:
    result = run_codex(REQUEST, workspace, TIMEOUT, lambda model: f"blocked {model}")
    assert (result.outcome, result.refusal) == (Outcome.REFUSED, "blocked fixture")
    assert result.tokens == Tokens(None, None, None, None)
    assert result.files == {}
    assert "private work prompt" not in json.dumps(requests(cli))


@pytest.mark.parametrize("model", ["", "unsupported"])
def test_empty_or_unavailable_configured_ids_are_refused(
    cli: Path, workspace: Path, data_dir: Path, model: str
) -> None:
    judge = CutoffGuard(DataDir(data_dir), datetime(2027, 1, 1, tzinfo=UTC))
    result = run_codex(replace(REQUEST, model=model), workspace, TIMEOUT, judge.codex)
    assert result.outcome is Outcome.REFUSED
    assert result.refusal == (
        "configured model 'unsupported' is absent from the Codex catalog"
        if model
        else "no model ID was configured for Codex"
    )
    assert not (cli / "requests.jsonl").exists()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("2026-13", ("named no cutoff month", None)), ("2026-07", ("later than", date(2026, 7, 1)))],
)
def test_cutoff_guard_refuses_before_work_and_asks_on_next_tick_only_if_uncached(
    cli: Path, workspace: Path, data_dir: Path, answer: str, expected: tuple[str, date | None]
) -> None:
    reason, cached = expected
    data = DataDir(data_dir)
    at = datetime(2027, 1, 1, tzinfo=UTC)
    table = CutoffTable(
        timedelta(days=30), {(CODEX, REQUEST.model): Published(date(2026, 6, 1), "fixture")}
    )
    judge = CutoffGuard(data, at, table)
    claim_answer = cli / "claim-answer"
    claim_answer.write_text(answer, encoding="utf-8")
    first = run_codex(REQUEST, workspace, TIMEOUT, judge.codex)
    assert first.outcome is Outcome.REFUSED
    assert first.refusal is not None
    assert reason in first.refusal
    assert (first.files, first.answer) == ({}, None)
    assert cached_claim(data, REQUEST.model, provider=CODEX) == cached
    assert judge.codex(REQUEST.model) == first.refusal
    sent = requests(cli)
    assert "private work prompt" not in json.dumps(sent)
    starts = [msg["params"] for msg in sent if msg.get("method") == "thread/start"]
    assert [msg["model"] for msg in starts] == [REQUEST.model, REQUEST.model]
    assert starts[1]["dynamicTools"] == []
    assert starts[1]["config"] == {"model_reasoning_effort": "low"}
    assert sent_prompts(sent) == [CLAIM_PROMPT]
    claim_answer.write_text("2026-06", encoding="utf-8")
    next_tick = CutoffGuard(data, at + timedelta(days=1), table)
    second = run_codex(REQUEST, workspace, TIMEOUT, next_tick.codex)
    if cached is None:
        assert second.outcome is Outcome.OK, second.stderr
        assert sent_prompts(requests(cli)) == [CLAIM_PROMPT, CLAIM_PROMPT, REQUEST.prompt]
        assert cached_claim(data, REQUEST.model, provider=CODEX) == date(2026, 6, 1)
    else:
        assert second.outcome is Outcome.REFUSED
        assert second.refusal is not None
        assert reason in second.refusal
        assert sent_prompts(requests(cli)) == [CLAIM_PROMPT]


def sent_prompts(sent: list[dict[str, Any]]) -> list[str]:
    return [msg["params"]["input"][0]["text"] for msg in sent if msg.get("method") == "turn/start"]


def test_a_configured_id_without_a_published_cutoff_never_starts_a_turn(
    cli: Path, workspace: Path, data_dir: Path
) -> None:
    judge = CutoffGuard(DataDir(data_dir), datetime(2027, 1, 1, tzinfo=UTC))
    result = run_codex(REQUEST, workspace, TIMEOUT, judge.codex)
    assert result.outcome is Outcome.REFUSED
    assert result.refusal == f"the model codex/{REQUEST.model} is not in the cutoff table"
    assert sent_prompts(requests(cli)) == []


def test_truncated_account_reply_is_redacted(cli: Path, workspace: Path) -> None:
    scenario(cli, "private-truncated")
    result = run_codex(REQUEST, workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.CRASH
    assert result.events[-1] == {"unparsed": "<private Codex RPC>"}
    assert "private account marker" not in json.dumps(result.events)


def test_startup_fails_if_the_command_is_missing(
    cli: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_launch, "BINARY", str(cli / "missing"))
    result = run_codex(REQUEST, workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.CRASH
    assert "missing" in result.stderr


@pytest.mark.parametrize(("name", "tokens"), [("success", 400), ("over-cap-before", 800)])
def test_tool_followup_is_not_sent_when_the_turn_budget_is_exhausted(
    cli: Path, workspace: Path, name: str, tokens: int
) -> None:
    scenario(cli, name)
    result = run_codex(replace(REQUEST, max_turns=2), workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.TURN_LIMIT, result.stderr
    assert [(c.id, c.result) for c in tool_calls(result.events)] == [
        ("write-first", "written"),
        ("read-back", None),
    ]
    assert not any(e.get("id") == 42 for e in requests(cli))
    assert result.files == {}
    assert result.tokens == Tokens(tokens, 0, None, tokens * 3 // 2)


@pytest.mark.parametrize("name", ["cap-before", "cap-after"])
def test_a_tool_response_and_final_answer_fit_a_two_response_cap(
    cli: Path, workspace: Path, name: str
) -> None:
    scenario(cli, name)
    result = run_codex(replace(REQUEST, max_turns=2), workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.OK, result.stderr
    assert result.files == {"output.txt": "staged"}


def test_forbidden_tools_and_malformed_arguments_return_denials(cli: Path, workspace: Path) -> None:
    scenario(cli, "forbidden-tools")
    result = run_codex(REQUEST, workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.OK, result.stderr
    calls = {c.id: (c.result, c.error) for c in tool_calls(result.events)}
    assert calls == {
        "write-first": ("written", False),
        "shell": ("tool unavailable for this role", True),
        "web": ("tool unavailable for this role", True),
        "invalid": ("invalid tool arguments", True),
    }


def test_claim_has_no_tools_and_returns_assistant_text(cli: Path, workspace: Path) -> None:
    scenario(cli, "claim")
    result = run_codex(replace(REQUEST, role=Role.CLAIM, max_turns=1), workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.OK, result.stderr
    assert result.answer == "assistant text"
    thread = next(e["params"] for e in requests(cli) if e.get("method") == "thread/start")
    assert thread["dynamicTools"] == []


def test_timeout_terminates_the_process_group_with_a_child(cli: Path, workspace: Path) -> None:
    scenario(cli, "timeout")
    result = run_codex(REQUEST, workspace, timedelta(seconds=3), allow)
    assert result.outcome is Outcome.TIMEOUT
    assert result.files == {}
    assert_child_stopped(cli)


def test_setup_exit_also_terminates_its_group_with_a_child(cli: Path, workspace: Path) -> None:
    scenario(cli, "setup-child")
    result = run_codex(REQUEST, workspace, TIMEOUT, allow)
    assert result.outcome is Outcome.OK, result.stderr
    assert_child_stopped(cli)


def assert_child_stopped(cli: Path) -> None:
    pid = int((cli / "child.pid").read_text(encoding="utf-8"))
    try:
        with (cli / "child.lock").open(encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.kill(pid, signal.SIGKILL)
        raise


def test_timeout_in_guard_never_sends_work(cli: Path, workspace: Path) -> None:
    entered, release = threading.Event(), threading.Event()

    def blocked(model: str) -> None:
        entered.set()
        release.wait(15)

    try:
        result = run_codex(REQUEST, workspace, timedelta(seconds=2), blocked)
        assert entered.is_set()
        assert result.outcome is Outcome.TIMEOUT
        assert "private work prompt" not in json.dumps(requests(cli))
    finally:
        release.set()


def test_timeout_while_a_tool_is_running_discards_its_output(
    cli: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    write = Files.write

    def blocked(files: Files, args: dict[str, str], deadline: float) -> str:
        value = write(files, args, deadline)
        entered.set()
        release.wait(15)
        return value

    monkeypatch.setattr(Files, "write", blocked)
    try:
        result = run_codex(REQUEST, workspace, timedelta(seconds=2), allow)
        assert entered.is_set()
        assert result.outcome is Outcome.TIMEOUT
        assert result.files == {}
        (call,) = tool_calls(result.events)
        assert (call.name, call.result) == (WRITE, None)
    finally:
        release.set()
