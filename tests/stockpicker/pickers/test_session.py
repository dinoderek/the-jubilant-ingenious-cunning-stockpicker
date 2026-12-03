"""The lean launch's command line and environment, and reading a session's events."""

import sys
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
    assert command("sonnet", "high", binary="/opt/claude")[0] == "/opt/claude"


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
    assert tokens([message, result]) == Tokens(1, 2, 0, 7)
    later = {"type": "assistant", "message": {"id": "a", "usage": usage(output_tokens=9)}}
    other = {"type": "assistant", "message": {"id": "b", "usage": usage()}}
    assert tokens([message, later, other]) == Tokens(2, 11, 0, 0)
    odd = {"type": "assistant", "message": {"usage": {"input_tokens": True, "output_tokens": -1}}}
    assert tokens([odd, {"type": "assistant", "message": "x"}]) == Tokens()
    assert Tokens.from_usage(None) == Tokens()
    assert Tokens(1, 2, 3, 4).to_data() == {
        "input": 1,
        "output": 2,
        "cache_creation": 3,
        "cache_read": 4,
    }


OK = {"type": "result", "is_error": False}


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
    ],
)
def test_the_outcome_follows_the_exit_and_the_events(
    code: int | None, events: list[dict[str, Any]], outcome: Outcome
) -> None:
    assert session._outcome(code, events) is outcome


def test_a_command_that_will_not_start_is_a_crash(tmp_path: Path) -> None:
    result = run_session([str(tmp_path / "missing")], tmp_path, timedelta(seconds=5))
    assert (result.outcome, result.exit, result.events) == (Outcome.CRASH, None, [])
    assert result.stderr.startswith("not started: ")


def test_a_session_runs_in_the_workspace_with_stdin_closed(tmp_path: Path) -> None:
    script = (
        "import json, os, sys; "
        "print(json.dumps({'type': 'result', 'is_error': False, 'cwd': os.getcwd(),"
        " 'stdin': sys.stdin.read(), 'claude': os.environ.get('CLAUDECODE')}))"
    )
    ticks = iter([10.0, 12.5])
    result = run_session(
        [sys.executable, "-c", script], tmp_path, timedelta(seconds=30), clock=lambda: next(ticks)
    )
    assert (result.outcome, result.exit, result.duration_ms) == (Outcome.OK, 0, 2500)
    (event,) = result.events
    assert (event["cwd"], event["stdin"], event["claude"]) == (str(tmp_path), "", None)
