"""The lean launch's command line and environment, and reading a session's events."""

import os
import signal
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.pickers import session
from stockpicker.pickers.session import (
    FILE_TOOLS,
    KICKOFF,
    Outcome,
    Tokens,
    command,
    read_events,
    run_session,
    session_env,
    tokens,
)
from stockpicker.pickers.session_process import signal_group

SHELL_AND_WEB = ("Bash", "PowerShell", "WebFetch", "WebSearch", "Task", "Agent")


def flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_the_launch_has_file_tools_only_and_the_designed_flags() -> None:
    argv = command("haiku", "low")
    assert argv[:3] == ["claude", "--print", KICKOFF]
    assert "\n" not in KICKOFF
    assert "CLAUDE.md" in KICKOFF
    assert (
        flag(argv, "--tools").split(",")
        == list(FILE_TOOLS)
        == flag(argv, "--allowedTools").split(",")
    )
    assert set(FILE_TOOLS) == {"Read", "Grep", "Glob", "Write", "Edit"}
    assert not any(tool in " ".join(argv) for tool in SHELL_AND_WEB)
    assert (flag(argv, "--model"), flag(argv, "--effort")) == ("haiku", "low")
    assert (flag(argv, "--output-format"), flag(argv, "--permission-prompts")) == (
        "stream-json",
        "none",
    )
    assert flag(argv, "--mcp-config") == '{"mcpServers":{}}'
    assert flag(argv, "--setting-sources") == ""
    for switch in (
        "--verbose",
        "--restricted",
        "--safe-mode",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
    ):
        assert switch in argv
    assert "--dangerously-skip-permissions" not in argv
    assert "--max-turns" not in argv


def test_a_turn_limit_adds_max_turns_and_changes_nothing_else() -> None:
    limited = command("haiku", "low", max_turns=25)
    assert limited[-2:] == ["--max-turns", "25"]
    assert limited[:-2] == command("haiku", "low")


def test_the_session_environment_drops_the_parents_claude_variables() -> None:
    parent = {
        "PATH": "/bin",
        "HOME": "/home/x",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SESSION_ID": "s",
        "CLAUDE_EFFORT": "max",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "CLAUDE_CONFIG_DIR": "/c",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "ANTHROPIC_API_KEY": "k",
    }
    assert session_env(parent) == {
        "PATH": "/bin",
        "HOME": "/home/x",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "CLAUDE_CONFIG_DIR": "/c",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "ANTHROPIC_API_KEY": "k",
    }


def test_unreadable_lines_are_kept_as_text() -> None:
    lines = ['{"type": "system"}', "", "not json", "[1]", '{"x": NaN}', '{"type": "res']
    lines.append('{"text": "cut \\ud83d"}')
    assert read_events(lines) == [
        {"type": "system"},
        {"unparsed": "not json"},
        {"unparsed": "[1]"},
        {"unparsed": '{"x": NaN}'},
        {"unparsed": '{"type": "res'},
        {"unparsed": '{"text": "cut \\ud83d"}'},
    ]


def usage(**counts: Any) -> dict[str, Any]:
    return {"input_tokens": 1, "output_tokens": 2, **counts}


def test_tokens_come_from_the_result_or_else_each_message() -> None:
    result = {"type": "result", "usage": usage(cache_read_input_tokens=7)}
    message = {"type": "assistant", "message": {"id": "a", "usage": usage(output_tokens=5)}}
    assert tokens([message, result]) == Tokens(1, 2, None, 7)
    later = {"type": "assistant", "message": {"id": "a", "usage": usage(output_tokens=9)}}
    other = {"type": "assistant", "message": {"id": "b", "usage": usage()}}
    assert tokens([message, later, other]) == Tokens(2, 11)
    odd = {"type": "assistant", "message": {"usage": {"input_tokens": True, "output_tokens": -1}}}
    assert tokens([odd, {"type": "assistant", "message": "x"}]) == Tokens()
    assert Tokens.from_usage(None) == Tokens()


def test_incomplete_result_preserves_observed_assistant_counts_and_measured_zero() -> None:
    def assistant(id_: str, **counts: int) -> dict[str, Any]:
        return {"type": "assistant", "message": {"id": id_, "usage": counts}}

    first = assistant("a", input_tokens=10, cache_creation_input_tokens=8)
    repeat = assistant("a", output_tokens=4)
    second = assistant("b", input_tokens=2, cache_read_input_tokens=10, output_tokens=1)
    error = {"type": "result", "is_error": True, "usage": {"cache_creation_input_tokens": 0}}
    assert tokens([first, repeat, second, error]) == Tokens(12, 5, 0, 10)
    assert tokens([first, repeat, second, {**error, "usage": None}]) == Tokens(12, 5, 8, 10)
    assert Tokens(1, 2, 3, 4).to_data() == {
        "input": 1,
        "output": 2,
        "cache_creation": 3,
        "cache_read": 4,
    }


OK = {"type": "result", "is_error": False}
TURN = Outcome.TURN_LIMIT


@pytest.mark.parametrize(
    ("code", "events", "outcome"),
    [
        (0, [OK], Outcome.OK),
        (None, [OK], Outcome.TIMEOUT),
        (1, [{"type": "result", "is_error": True}], Outcome.CRASH),
        (0, [], Outcome.CRASH),
        (0, [{"type": "result", "is_error": True}], Outcome.CRASH),
        (3, [OK], Outcome.CRASH),
        (
            1,
            [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}],
            Outcome.USAGE_LIMIT,
        ),
        (
            0,
            [{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}, OK],
            Outcome.OK,
        ),
        (0, [{"type": "rate_limit_event", "rate_limit_info": "?"}, OK], Outcome.OK),
        # A session that finished was not stopped by a limit it heard about.
        (
            0,
            [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}, OK],
            Outcome.OK,
        ),
        (1, [{"type": "assistant", "error": "rate_limit"}], Outcome.USAGE_LIMIT),
        (1, [{"type": "assistant", "error": "overloaded"}], Outcome.CRASH),
        (1, [{"type": "result", "is_error": True, "api_error_status": 429}], Outcome.USAGE_LIMIT),
        (1, [{"type": "result", "is_error": True, "api_error_status": 500}], Outcome.CRASH),
        (1, [{"type": "result", "subtype": "error_max_turns", "is_error": True}], TURN),
        (0, [{"type": "result", "subtype": "error_max_turns", "is_error": False}], TURN),
        (None, [{"type": "result", "subtype": "error_max_turns"}], Outcome.TIMEOUT),
        (0, [{"type": "result", "subtype": "error_max_turns"}, OK], Outcome.OK),
    ],
)
def test_the_outcome_follows_the_exit_and_the_events(
    code: int | None, events: list[dict[str, Any]], outcome: Outcome
) -> None:
    assert session._outcome(code, events) is outcome


def allow(_: str) -> str | None:
    return None


INIT = "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'm-1'}), flush=True); "
RESULT = "print(json.dumps({'type': 'result', 'is_error': False})); "


def python(body: str) -> list[str]:
    return [sys.executable, "-c", "import json, os, sys, time; " + body]


def test_a_command_that_will_not_start_is_a_crash(tmp_path: Path) -> None:
    result = run_session([str(tmp_path / "missing")], tmp_path, timedelta(seconds=5), allow)
    assert (result.outcome, result.exit, result.events) == (Outcome.CRASH, None, [])
    assert result.stderr.startswith("not started: ")
    assert (result.model, result.refusal) == (None, None)


def test_a_session_runs_in_the_workspace_with_stdin_closed(tmp_path: Path) -> None:
    script = python(
        INIT + "print(json.dumps({'type': 'result', 'is_error': False, 'cwd': os.getcwd(),"
        " 'stdin': sys.stdin.read(), 'claude': os.environ.get('CLAUDECODE')}))"
    )
    ticks = iter([10.0, 12.5])
    seen: list[str] = []

    def guard(model: str) -> str | None:
        seen.append(model)
        return None

    result = run_session(script, tmp_path, timedelta(seconds=30), guard, clock=lambda: next(ticks))
    assert (result.outcome, result.exit, result.duration_ms) == (Outcome.OK, 0, 2500)
    assert (result.model, result.refusal, seen) == ("m-1", None, ["m-1"])
    _, event = result.events
    assert (event["cwd"], event["stdin"], event["claude"]) == (str(tmp_path), "", None)


def stat(pid: str) -> str:
    """A process's state, as `ps` gives it."""
    ps = ["ps", "-o", "stat=", "-p", pid]
    return subprocess.run(ps, capture_output=True, text=True, check=True).stdout.strip()


# An init event naming the session by its PID, so the guard can see its state.
NAMED = (
    "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': str(os.getpid())}),"
    " flush=True); "
)


def test_a_refused_session_is_killed_while_paused_at_its_init_event(tmp_path: Path) -> None:
    states: list[str] = []

    def refuse(model: str) -> str | None:
        states.append(stat(model))
        return f"no {model}"

    # Left running, it would sleep long past the test.
    result = run_session(python(NAMED + "time.sleep(600)"), tmp_path, timedelta(minutes=10), refuse)
    assert (result.outcome, result.refusal) == (Outcome.REFUSED, f"no {result.model}")
    assert result.exit is not None
    (state,) = states
    assert state.startswith("T"), state


def test_the_session_is_paused_while_the_guard_decides_and_resumed_if_allowed(
    tmp_path: Path,
) -> None:
    states: list[str] = []

    def guard(model: str) -> str | None:
        states.append(stat(model))
        (tmp_path / "go").touch()
        return None

    # It cannot finish until the guard has seen it: it waits for the file the guard makes.
    waits = "while not os.path.exists('go'): time.sleep(0.01)\n"
    script = python(NAMED + "\n" + waits + RESULT)
    result = run_session(script, tmp_path, timedelta(seconds=30), guard)
    assert result.outcome is Outcome.OK
    (state,) = states
    assert state.startswith("T"), state


def test_a_refusal_that_comes_after_the_timeout_still_refuses_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended = threading.Event()
    wait = session._wait

    def waited(process: Any, timeout: timedelta, gone: Any) -> int | None:
        code = wait(process, timeout, gone)
        ended.set()
        return code

    def slow(model: str) -> str | None:
        assert ended.wait(30)
        return "too late"

    monkeypatch.setattr(session, "_wait", waited)
    # The session never finishes by itself: the timeout kills it while the guard decides.
    result = run_session(python(INIT + "time.sleep(600)"), tmp_path, timedelta(seconds=1), slow)
    assert (result.outcome, result.exit, result.refusal) == (Outcome.REFUSED, None, "too late")


def test_a_process_that_left_the_group_cannot_hold_the_session_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "READ_GRACE", timedelta(milliseconds=200))
    # It starts a sleeper in a new session, holding stdout, and records its PID.
    escape = (
        "import subprocess; p = subprocess.Popen([sys.executable, '-c',"
        " 'import time; time.sleep(600)'], start_new_session=True);"
        " open('escaped', 'w').write(str(p.pid)); "
    )
    try:
        result = run_session(python(escape + INIT + RESULT), tmp_path, timedelta(seconds=30), allow)
        assert (result.outcome, result.model) == (Outcome.OK, "m-1")
    finally:
        os.kill(int((tmp_path / "escaped").read_text(encoding="utf-8")), signal.SIGKILL)


def test_only_the_first_init_event_is_put_to_the_guard(tmp_path: Path) -> None:
    second = "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'm-2'})); "
    seen: list[str] = []

    def guard(model: str) -> str | None:
        seen.append(model)
        return None

    result = run_session(python(INIT + second + RESULT), tmp_path, timedelta(seconds=30), guard)
    assert (result.outcome, result.model, seen) == (Outcome.OK, "m-1", ["m-1"])


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        (RESULT, Outcome.REFUSED),
        (
            "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': ''})); " + RESULT,
            Outcome.REFUSED,
        ),
        (
            "print('[]'); print(json.dumps({'type': 'system', 'subtype': 'init'})); " + RESULT,
            Outcome.REFUSED,
        ),
        ("sys.exit(3)", Outcome.CRASH),
    ],
    ids=["no-init", "empty-model", "no-model", "crash"],
)
def test_a_session_that_reports_no_model_is_refused_unless_it_failed_anyway(
    tmp_path: Path, body: str, outcome: Outcome
) -> None:
    result = run_session(python(body), tmp_path, timedelta(seconds=30), allow)
    assert (result.outcome, result.model) == (outcome, None)
    assert result.refusal == (session.NO_MODEL if outcome is Outcome.REFUSED else None)


def test_a_guard_that_raises_kills_the_session_and_raises_in_the_caller(
    tmp_path: Path,
) -> None:
    def broken(model: str) -> str | None:
        raise RuntimeError(f"cannot judge {model}")

    script = python(INIT + "time.sleep(600)")
    with pytest.raises(RuntimeError, match="cannot judge m-1"):
        run_session(script, tmp_path, timedelta(minutes=10), broken)


@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_signalling_a_group_with_nothing_left_alive_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    # ESRCH, or on macOS EPERM, once every process of the group has exited unreaped.
    sent: list[tuple[int, int]] = []

    def killpg(group: int, number: int) -> None:
        sent.append((group, number))
        raise error

    monkeypatch.setattr(os, "killpg", killpg)
    signal_group(12345, signal.SIGSTOP)
    assert sent == [(12345, signal.SIGSTOP)]


def test_signalling_a_group_raises_any_other_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def killpg(group: int, number: int) -> None:
        raise OSError("something else")

    monkeypatch.setattr(os, "killpg", killpg)
    with pytest.raises(OSError, match="something else"):
        signal_group(12345, signal.SIGSTOP)
