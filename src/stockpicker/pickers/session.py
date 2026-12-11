"""One headless Claude CLI session: the lean launch, a hard timeout, and what it did.

`command` is the lean launch: print mode with a one-line kickoff, streaming
JSON events, and only the file tools (`FILE_TOOLS`), pre-approved so nothing
prompts. There is no shell and no web tool, so the session cannot reach the
network: the tool list enforces it, not the prompt. `--restricted` confines
the file tools to the working directory, the workspace, and ignores user,
project and local settings. `--safe-mode` loads no `CLAUDE.md` memory (the
user's, or any above the workspace; the kickoff has the agent read the
workspace's own), plugins, hooks or custom agents. There are no MCP servers,
no slash commands or skills, and no saved session. A researcher session
(`stockpicker.research.researcher`) uses the same launch with its own prompt
and tools, and a turn limit (`--max-turns`); the picker's has none.

`run_session` starts the command in the workspace, in a process group of its
own, with stdin closed and the parent's `CLAUDE*` variables removed but for
credentials and provider choices (`KEPT_ENV`), so a session started from
inside another Claude session runs as one started from cron. Past the timeout
it kills the whole group, so nothing it started is left running.

Every session passes a guard (`Guard`; the cutoff guard is
`stockpicker.pickers.cutoff`). The CLI's `system` init event reports the
exact model ID before the model is called. Once that line is read, the
session's group is stopped (`SIGSTOP`) and the guard gets the ID and returns
why the session is refused, or None. A refused session's group is killed; an
allowed one continues (`SIGCONT`). A session may finish before its line is
read: a refusal still refuses it. The timeout runs on while the guard
decides. The outcome:

- `refused`: the guard refused the session, or a session that would be `ok`
  never reported a model ID. Final: the caller does not retry, and uses
  nothing the session wrote.
- `timeout`: killed at the timeout.
- `turn-limit`: the turn limit stopped it: its last result event's subtype is
  `error_max_turns`, whatever its exit status.
- `ok`: exited 0 with a last result event that is not an error, whatever else
  it reported.
- `usage-limit`: otherwise, the CLI said the account's usage limit is reached
  (a rejected `rate_limit_event`, an assistant message with error
  `rate_limit`, or an error result with API status 429). Retrying cannot help.
- `crash`: anything else, including a command that would not start.

Tokens come from the last result event's usage, with missing counters filled
from the last counts reported for each distinct assistant message.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import IO, Any

from stockpicker.core.records import encode_json
from stockpicker.pickers.session_process import signal_group

BINARY = "claude"
KICKOFF = "Read CLAUDE.md in this directory and follow it."
FILE_TOOLS = ("Read", "Grep", "Glob", "Write", "Edit")
NO_MCP_SERVERS = '{"mcpServers":{}}'
# Credentials and provider choices a headless session may need; every other CLAUDE*
# variable, such as those tying a process to a parent Claude session, is dropped.
KEPT_ENV = frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"})
KEPT_ENV_PREFIX = "CLAUDE_CODE_USE_"

STDERR_KEPT = 20_000
# How long to keep reading stdout after the group is gone: only a process that left
# the group can still hold it open.
READ_GRACE = timedelta(seconds=5)
USAGE_LIMIT_STATUS = 429
MAX_TURNS = "error_max_turns"

Clock = Callable[[], float]
Guard = Callable[[str], str | None]
"""Given the model ID used for admission, why the session is refused, or None."""
NO_MODEL = "the session reported no model ID"


class Outcome(StrEnum):
    """How a session ended."""

    OK = "ok"
    REFUSED = "refused"
    CRASH = "crash"
    TIMEOUT = "timeout"
    TURN_LIMIT = "turn-limit"
    USAGE_LIMIT = "usage-limit"


class GuardUsageLimitError(Exception):
    """The prerequisite cutoff claim could not run within the current usage allowance."""


@dataclass(frozen=True)
class Tokens:
    """Fresh input, output, cache writes and cache reads. None means unavailable."""

    input: int | None = None
    output: int | None = None
    cache_creation: int | None = None
    cache_read: int | None = None

    def __add__(self, other: Tokens) -> Tokens:
        return Tokens(
            _sum_counts(self.input, other.input),
            _sum_counts(self.output, other.output),
            _sum_counts(self.cache_creation, other.cache_creation),
            _sum_counts(self.cache_read, other.cache_read),
        )

    def to_data(self) -> dict[str, int | None]:
        """The counts as a JSON object."""
        return {
            "input": self.input,
            "output": self.output,
            "cache_creation": self.cache_creation,
            "cache_read": self.cache_read,
        }

    def with_fallback(self, fallback: Tokens) -> Tokens:
        """Keep each reported count, filling gaps with the fallback's counts."""
        counts = fallback.to_data()
        counts.update((name, count) for name, count in self.to_data().items() if count is not None)
        return Tokens(**counts)

    @classmethod
    def from_usage(cls, usage: Any) -> Tokens:
        """The observed counts in a Claude CLI `usage` object."""
        if not isinstance(usage, Mapping):
            return cls()
        return cls(
            _count(usage, "input_tokens"),
            _count(usage, "output_tokens"),
            _count(usage, "cache_creation_input_tokens"),
            _count(usage, "cache_read_input_tokens"),
        )


def _sum_counts(left: int | None, right: int | None) -> int | None:
    return None if left is None and right is None else (left or 0) + (right or 0)


@dataclass(frozen=True)
class SessionResult:
    """What one session did: its outcome, exit status (None if killed or never started),
    wall-clock duration, tokens, its stream of JSON events, its stderr, the exact model ID
    it reported (None if none), and why it was refused (None unless refused).

    Codex keeps requested settings separate and exposes its staged files and assistant
    answer only after an admitted, completed turn. Its events include raw CLI events
    and tool call/result blocks that the research evidence reader can pair by ID.
    """

    outcome: Outcome
    exit: int | None
    duration_ms: int
    tokens: Tokens
    events: list[dict[str, Any]] = field(default_factory=list)
    stderr: str = ""
    model: str | None = None
    refusal: str | None = None
    requested_model: str | None = None
    requested_effort: str | None = None
    reported_effort: str | None = None
    answer: str | None = None
    files: Mapping[str, str] = field(default_factory=dict)


def command(
    model: str,
    effort: str,
    *,
    prompt: str = KICKOFF,
    tools: Sequence[str] = FILE_TOOLS,
    max_turns: int | None = None,
) -> list[str]:
    """The lean launch's command line: by default the picker's, with its kickoff and file
    tools and no turn limit; a researcher passes its own prompt, tools and turn limit."""
    allowed = ",".join(tools)
    limit = () if max_turns is None else ("--max-turns", str(max_turns))
    return [
        *(BINARY, "--print", prompt),
        *("--output-format", "stream-json", "--verbose"),
        *("--model", model, "--effort", effort),
        *("--tools", allowed, "--allowedTools", allowed, "--permission-prompts", "none"),
        "--restricted",
        "--safe-mode",
        *("--strict-mcp-config", "--mcp-config", NO_MCP_SERVERS),
        *("--setting-sources", ""),
        "--disable-slash-commands",
        "--no-session-persistence",
        *limit,
    ]


def session_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment without the parent's `CLAUDE*` variables, but for its credentials
    and provider choices."""
    return {
        k: v
        for k, v in environ.items()
        if not k.startswith("CLAUDE") or k in KEPT_ENV or k.startswith(KEPT_ENV_PREFIX)
    }


def run_session(
    argv: Sequence[str],
    workspace: Path,
    timeout: timedelta,
    guard: Guard,
    clock: Clock = time.monotonic,
) -> SessionResult:
    """Runs one session in `workspace`, past `guard` (module docstring), killing its
    process group at `timeout`."""
    with tempfile.TemporaryDirectory(prefix="stockpicker-session-") as scratch:
        err = Path(scratch) / "stderr"
        started = clock()
        with err.open("wb") as stderr:
            try:
                process = subprocess.Popen(
                    list(argv),
                    cwd=workspace,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    env=session_env(os.environ),
                    start_new_session=True,
                )
            except OSError as error:
                return SessionResult(Outcome.CRASH, None, 0, Tokens(), [], f"not started: {error}")
            watch = _Watch(process, guard)
            code = _wait(process, timeout, watch.gone)
            lines = watch.finish()
        duration = round((clock() - started) * 1000)
        events = read_events(lines)
        text = err.read_bytes().decode("utf-8", errors="replace")[-STDERR_KEPT:]
    outcome, refusal = _outcome(code, events), watch.refusal
    if refusal is None and watch.model is None and outcome is Outcome.OK:
        refusal = NO_MODEL
    if refusal is not None:
        outcome = Outcome.REFUSED
    elif watch.limited:
        outcome = Outcome.USAGE_LIMIT
    return SessionResult(
        outcome, code, duration, tokens(events), events, text, watch.model, refusal
    )


class _Watch:
    """Reads a session's stdout on a thread of its own, and puts the model ID of its first
    `system` init event to the guard, killing the process group if the guard refuses."""

    def __init__(self, process: subprocess.Popen[bytes], guard: Guard):
        self._process = process
        self._guard = guard
        self._lines: list[str] = []
        self._error: Exception | None = None
        # Held to signal the group, and by `gone`: `_wait` signals it last, and reaps
        # it, after which its ID may name another group.
        self._lock = threading.Lock()
        self._gone = False
        self._judging = threading.Event()
        self._judged = threading.Event()
        self.model: str | None = None
        self.refusal: str | None = None
        self.limited = False
        self._thread = threading.Thread(target=self._read, args=(process.stdout,), daemon=True)
        self._thread.start()

    def _read(self, stdout: IO[bytes]) -> None:
        try:
            for line in _lines(stdout):
                self._lines.append(line)
                if self.model is None:
                    self._check(line)
        except Exception as error:  # re-raised by `finish`, in the caller's thread
            self._error = error
            self._kill()

    def _check(self, line: str) -> None:
        model = _reported_model(line)
        if model is None:
            return
        self.model = model
        self._judging.set()
        try:
            self._signal(signal.SIGSTOP)
            self.refusal = self._guard(model)
            self._signal(signal.SIGCONT if self.refusal is None else signal.SIGKILL)
        except GuardUsageLimitError:
            self.limited = True
            self._kill()
        finally:
            self._judged.set()

    def _kill(self) -> None:
        self._signal(signal.SIGKILL)

    def _signal(self, number: signal.Signals) -> None:
        with self._lock:
            if not self._gone:
                signal_group(self._process.pid, number)

    def gone(self) -> None:
        """Marks the group gone: from now on only `_wait` signals it, then reaps it."""
        with self._lock:
            self._gone = True

    def finish(self) -> list[str]:
        """The lines the session wrote, once the guard has judged any model it reported:
        all of them, unless a process that left the group still holds stdout after
        `READ_GRACE`; re-raises the guard's error, if it raised one."""
        self._thread.join(READ_GRACE.total_seconds())
        if self._judging.is_set():
            self._judged.wait()
            self._thread.join(READ_GRACE.total_seconds())
        if self._error is not None:
            raise self._error
        return list(self._lines)


def _lines(stream: IO[bytes]) -> Iterator[str]:
    for raw in stream:
        yield raw.decode("utf-8", errors="replace").rstrip("\r\n")


def _reported_model(line: str) -> str | None:
    """The model ID a `system` init event line reports, else None."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict) or (event.get("type"), event.get("subtype")) != (
        "system",
        "init",
    ):
        return None
    model = event.get("model")
    return model if isinstance(model, str) and model else None


def _wait(
    process: subprocess.Popen[bytes], timeout: timedelta, gone: Callable[[], None]
) -> int | None:
    """The exit status, or None if the timeout killed it; either way, no process of its
    group is left running. `gone` is called once the leader has exited or timed out,
    before the group is killed and reaped."""
    try:
        code: int | None = process.wait(timeout.total_seconds())
    except subprocess.TimeoutExpired:
        code = None
    gone()
    # A killed leader is not reaped yet, and after a normal exit the group's ID stays
    # reserved while any member lives, so the ID cannot name another group.
    _kill_group(process.pid)
    process.wait()
    return code


def _kill_group(group: int) -> None:
    signal_group(group, signal.SIGKILL)


def read_events(lines: Iterable[str]) -> list[dict[str, Any]]:
    """The JSON object on each non-blank line; any other line, or an object the ledger
    could not write as UTF-8 (such as one holding a lone surrogate), is kept as
    `{"unparsed": …}`."""
    events: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line, parse_constant=_reject)
        except ValueError:
            event = None
        events.append(event if isinstance(event, dict) and _writable(event) else {"unparsed": line})
    return events


def _writable(event: dict[str, Any]) -> bool:
    try:
        encode_json(event).encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _reject(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _outcome(code: int | None, events: Sequence[Mapping[str, Any]]) -> Outcome:
    if code is None:
        return Outcome.TIMEOUT
    results = [e for e in events if e.get("type") == "result"]
    if results and results[-1].get("subtype") == MAX_TURNS:
        return Outcome.TURN_LIMIT
    if code == 0 and results and results[-1].get("is_error") is False:
        return Outcome.OK
    if any(_limited(e) for e in events):
        return Outcome.USAGE_LIMIT
    return Outcome.CRASH


def _limited(event: Mapping[str, Any]) -> bool:
    """Whether an event says the account's usage limit is reached."""
    kind = event.get("type")
    info = event.get("rate_limit_info")
    if kind == "rate_limit_event" and isinstance(info, Mapping):
        return info.get("status") == "rejected"
    if kind == "assistant":
        return event.get("error") == "rate_limit"
    return (
        kind == "result"
        and event.get("is_error") is True
        and event.get("api_error_status") == USAGE_LIMIT_STATUS
    )


def tokens(events: Sequence[Mapping[str, Any]]) -> Tokens:
    """The session's tokens from its last result and distinct assistant messages."""
    result = Tokens()
    messages: dict[str | int, Tokens] = {}
    for event in events:
        if event.get("type") == "result":
            result = Tokens.from_usage(event.get("usage"))
        message = event.get("message")
        if event.get("type") == "assistant" and isinstance(message, Mapping):
            key = message.get("id")
            if not isinstance(key, str):
                key = len(messages)
            current = Tokens.from_usage(message.get("usage"))
            messages[key] = current.with_fallback(messages.get(key, Tokens()))
    return result.with_fallback(sum(messages.values(), Tokens()))


def _count(usage: Mapping[str, Any], key: str) -> int | None:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
