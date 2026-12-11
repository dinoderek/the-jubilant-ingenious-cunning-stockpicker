"""One isolated Codex CLI session, admitted before sending its work prompt."""

from __future__ import annotations

import json
import tempfile
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import IO

from stockpicker.pickers import codex_launch as launch
from stockpicker.pickers.codex_stdio import (
    Event,
    ProtocolError,
    Stdio,
    call_before,
    obj,
    required_text,
    stderr_tail,
)
from stockpicker.pickers.codex_tools import Files, Role, Tool, role_tools
from stockpicker.pickers.codex_usage import Usage
from stockpicker.pickers.session import (
    STDERR_KEPT,
    USAGE_LIMIT_STATUS,
    Guard,
    GuardUsageLimitError,
    Outcome,
    SessionResult,
)

ALLOWED_ITEMS = {"userMessage", "agentMessage", "reasoning", "dynamicToolCall"}
LIMIT_ERRORS = {"usageLimitExceeded", "rateLimitExceeded"}
TURN_NOTIFICATIONS = {
    "error",
    "item/completed",
    "item/started",
    "model/rerouted",
    "rawResponse/completed",
    "rawResponseItem/completed",
    "thread/tokenUsage/updated",
}
MAX_CALLS = 256


@dataclass(frozen=True)
class CodexRequest:
    """Stable role instructions and tool definitions are installed before the work prompt."""

    model: str
    effort: str
    role: Role
    instructions: str
    prompt: str
    max_turns: int = 32
    web_tools: Mapping[str, Tool] = field(default_factory=dict)


class _StoppedError(Exception):
    def __init__(self, outcome: Outcome, detail: str) -> None:
        super().__init__(detail)
        self.outcome = outcome


def run_codex(
    request: CodexRequest, workspace: Path, timeout: timedelta, guard: Guard
) -> SessionResult:
    """Run a fresh session. Only OK exposes the staged file writes and assistant answer."""
    started = time.monotonic()
    deadline = started + timeout.total_seconds()
    work = _Work(request, Files(workspace))
    with tempfile.TemporaryDirectory(prefix="stockpicker-codex-") as scratch:
        root = Path(scratch).resolve()
        err = root / "stderr"
        problem = ""
        try:
            with err.open("wb") as stderr:
                _run(work, root, stderr, deadline, guard)
        except _StoppedError as stopped:
            outcome, problem = stopped.outcome, str(stopped)
        except GuardUsageLimitError as error:
            outcome, problem = Outcome.USAGE_LIMIT, str(error)
        except launch.UnsupportedModelError as error:
            outcome, problem = Outcome.REFUSED, str(error)
        except TimeoutError:
            outcome, problem = Outcome.TIMEOUT, "Codex session deadline expired"
        except (OSError, ValueError) as error:
            outcome, problem = Outcome.CRASH, str(error)
        else:
            outcome = Outcome.OK
        diagnostic = stderr_tail(err, STDERR_KEPT) if err.exists() else ""
    return SessionResult(
        outcome=outcome,
        exit=None,
        duration_ms=round((time.monotonic() - started) * 1000),
        tokens=work.usage.tokens(),
        events=work.events,
        stderr="\n".join(filter(None, (diagnostic, problem))),
        model=work.model,
        refusal=problem if outcome is Outcome.REFUSED else None,
        requested_model=request.model,
        requested_effort=request.effort,
        reported_effort=work.effort,
        answer=next(reversed(work.answers.values()), None) if outcome is Outcome.OK else None,
        files=work.files.written if outcome is Outcome.OK else {},
    )


def _run(work: _Work, root: Path, stderr: IO[bytes], deadline: float, guard: Guard) -> None:
    request = work.request
    if not request.model.strip():
        raise _StoppedError(Outcome.REFUSED, "no model ID was configured for Codex")
    if request.max_turns < 1:
        raise ProtocolError("Codex max_turns must be positive")
    argv = launch.launch_args(root, stderr, deadline, request.model, request.effort)
    with launch.process_group(argv, root, stderr) as process:
        client = Stdio(process, deadline)
        work.events = client.events
        client.rpc(
            "initialize",
            {
                "clientInfo": {"name": "stockpicker", "version": "0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        client.send({"method": "initialized"})
        if launch.PROVIDER == "openai":
            _require_subscription(client)
        work.thread = _thread(work, client, root)
        _check_inventory(client, work.thread)
        refused = call_before(lambda: guard(request.model), deadline)
        if refused is not None:
            raise _StoppedError(Outcome.REFUSED, refused)
        _turn(work, client)


def _require_subscription(client: Stdio) -> None:
    account = client.rpc("account/read", {"refreshToken": False}).get("account")
    if not isinstance(account, Mapping) or account.get("type") != "chatgpt":
        raise ProtocolError("Codex requires an existing ChatGPT subscription sign-in")
    limits = client.rpc("account/rateLimits/read", {})
    if limits.get("ordinaryUsageAllowed") is not True:
        raise _StoppedError(Outcome.USAGE_LIMIT, "included Codex subscription usage unavailable")


def _thread(work: _Work, client: Stdio, root: Path) -> str:
    request = work.request
    result = client.rpc(
        "thread/start",
        {
            "model": request.model,
            "modelProvider": launch.PROVIDER,
            "allowProviderModelFallback": False,
            "config": {"model_reasoning_effort": request.effort},
            "serviceTier": "default",
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "cwd": str(root),
            "ephemeral": True,
            "environments": [],
            "selectedCapabilityRoots": [],
            "baseInstructions": request.instructions,
            "developerInstructions": "",
            "dynamicTools": [tool.definition(name) for name, tool in work.tools.items()],
            "experimentalRawEvents": True,
        },
    )
    work.model = _optional_text(result.get("model"))
    work.effort = _optional_text(result.get("reasoningEffort"))
    _verify_report(work.model, request.model, "model")
    _verify_report(work.effort, request.effort, "reasoning effort")
    thread = obj(result.get("thread"))
    _check_controls(result, thread, root)
    return required_text(thread.get("id"))


def _optional_text(value: object) -> str | None:
    return None if value is None else required_text(value)


def _verify_report(seen: str | None, requested: str, label: str) -> None:
    if seen is not None and seen != requested:
        raise _StoppedError(
            Outcome.REFUSED, f"configured {label} {requested}, Codex reported {seen}"
        )


def _check_controls(result: Event, thread: Event, root: Path) -> None:
    if (
        result.get("modelProvider") != launch.PROVIDER
        or result.get("approvalPolicy") != "never"
        or result.get("serviceTier") != "default"
        or result.get("cwd") != str(root)
        or result.get("sandbox") != {"type": "readOnly", "networkAccess": False}
        or result.get("instructionSources") != []
        or thread.get("ephemeral") is not True
    ):
        raise ProtocolError("Codex did not confirm the required thread controls")


def _check_inventory(client: Stdio, thread: str) -> None:
    inventory = client.rpc("mcpServerStatus/list", {"threadId": thread, "limit": 100})
    servers = inventory.get("data")
    if not isinstance(servers, list) or inventory.get("nextCursor", "missing") is not None:
        raise ProtocolError("incomplete Codex MCP inventory")
    for server in servers:
        entry = obj(server)
        if entry.get("runtimeStatus") != "disabled" or entry.get("tools") != {}:
            raise ProtocolError("a Codex MCP server was not disabled")


def _turn(work: _Work, client: Stdio) -> None:
    early: list[Event] = []
    response = client.rpc(
        "turn/start",
        {
            "threadId": work.thread,
            "environments": [],
            "input": [{"type": "text", "text": work.request.prompt, "textElements": []}],
        },
        pending=early,
    )
    started = obj(response.get("turn"))
    if started.get("status") != "inProgress" or not isinstance(started.get("items"), list):
        raise ProtocolError("Codex sent an invalid turn acknowledgement")
    work.turn = required_text(started.get("id"))
    pending = deque(early)
    while True:
        event = pending.popleft() if pending else client.receive()
        if work.handle(event, client):
            return


@dataclass(frozen=True)
class _RawCall:
    name: str
    args: Event
    response: int


@dataclass
class _Work:
    request: CodexRequest
    files: Files
    events: list[Event] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    tools: dict[str, Tool] = field(init=False)
    model: str | None = None
    effort: str | None = None
    answers: dict[str, str] = field(default_factory=dict)
    thread: str = ""
    turn: str = ""
    calls: dict[str, Event] = field(default_factory=dict)
    raw_calls: dict[str, _RawCall] = field(default_factory=dict)
    tool_receipts: dict[str, int] = field(default_factory=dict)
    active_items: dict[str, str] = field(default_factory=dict)
    limited: bool = False

    def __post_init__(self) -> None:
        self.tools = role_tools(self.request.role, self.files, self.request.web_tools)

    def handle(self, event: Event, client: Stdio) -> bool:
        method, params = event.get("method"), obj(event.get("params", {}))
        if method is None or ("id" in event and method != "item/tool/call"):
            raise ProtocolError("unexpected Codex reply or capability request")
        _check_scope(method, params, self.thread, self.turn)
        if method == "item/tool/call":
            self.tool_call(event, params, client)
        elif method == "rawResponseItem/completed":
            self.raw_item(obj(params.get("item")))
        elif method == "rawResponse/completed":
            self.usage.response(required_text(params.get("responseId")), params.get("usage"))
            if len(self.usage.responses) > self.request.max_turns:
                raise _StoppedError(Outcome.TURN_LIMIT, "Codex exceeded the turn limit")
        elif method == "thread/tokenUsage/updated":
            self.usage.cumulative(obj(obj(params.get("tokenUsage")).get("total")))
        elif method in {"item/started", "item/completed"}:
            self.item(method, obj(params.get("item")))
        elif method == "model/rerouted":
            self.model = required_text(params.get("toModel"))
            _verify_report(self.model, self.request.model, "model")
        elif method == "error":
            self.limited |= _is_limited(params.get("error"))
        elif method == "turn/completed":
            self.complete(obj(params.get("turn")))
            return True
        return False

    def complete(self, turn: Event) -> None:
        if turn.get("id") != self.turn:
            raise ProtocolError("Codex completed a different turn")
        status = required_text(turn.get("status"))
        if status not in {"completed", "failed", "interrupted"}:
            raise ProtocolError("invalid Codex terminal status")
        items = turn.get("items")
        if not isinstance(items, list):
            raise ProtocolError("Codex completed a turn without its items")
        for entry in items:
            item = obj(entry)
            item_id, kind = _item_identity(item)
            if kind == "agentMessage" and self.answers.get(item_id) != _assistant_text(item):
                raise ProtocolError("Codex terminal assistant text did not match a completed item")
        if (
            status == "completed"
            and turn.get("error") is None
            and len(self.usage.responses) > max(self.tool_receipts.values(), default=0)
            and self.raw_calls.keys() == self.tool_receipts.keys()
            and not self.active_items
        ):
            return
        if self.limited or _is_limited(turn.get("error")):
            raise _StoppedError(Outcome.USAGE_LIMIT, "Codex reported a usage limit")
        raise ProtocolError("Codex work did not complete")

    def item(self, method: str, item: Event) -> None:
        item_id, kind = _item_identity(item)
        if method == "item/started":
            if self.active_items.setdefault(item_id, kind) != kind:
                raise ProtocolError("Codex changed a turn item's type")
            return
        if self.active_items.pop(item_id, kind) != kind:
            raise ProtocolError("Codex changed a turn item's type")
        if kind == "agentMessage":
            text = _assistant_text(item)
            if self.answers.setdefault(item_id, text) != text:
                raise ProtocolError("Codex changed a completed assistant message")

    def raw_item(self, item: Event) -> None:
        if item.get("type") == "function_call":
            # The raw item precedes its response completion. The tool request itself
            # can arrive on either side of the completion notification.
            call_id = required_text(item.get("call_id"))
            name = required_text(item.get("name"))
            args = obj(json.loads(required_text(item.get("arguments"))))
            original = self.raw_calls.setdefault(
                call_id, _RawCall(name, args, len(self.usage.responses) + 1)
            )
            if (original.name, original.args) != (name, args):
                raise ProtocolError("Codex reused a raw tool call ID for different arguments")
        elif item.get("type") == "function_call_output":
            call_id = required_text(item.get("call_id"))
            served = self.calls.get(call_id)
            if served is None or item.get("output") != served["contentItems"][0]["text"]:
                raise ProtocolError("Codex receipt did not match the served tool result")
            completed = max(self.raw_calls[call_id].response, len(self.usage.responses))
            self.tool_receipts.setdefault(call_id, completed)

    def tool_call(self, event: Event, params: Event, client: Stdio) -> None:
        request = event.get("id")
        if type(request) not in (int, str):
            raise ProtocolError("invalid Codex tool request identifier")
        if params.get("threadId") != self.thread or params.get("turnId") != self.turn:
            raise ProtocolError("unscoped Codex tool call")
        call_id = required_text(params.get("callId"))
        name = required_text(params.get("tool"))
        args = obj(params.get("arguments"))
        original = self.raw_calls.get(call_id)
        if original is None or (original.name, original.args) != (name, args):
            raise ProtocolError("Codex tool request did not match its raw function call")
        response = self.calls.get(call_id)
        self.check_tool_budget(original)
        if response is None:
            response = self.call_new(call_id, name, args, client.deadline)
        client.send({"id": request, "result": response})

    def check_tool_budget(self, raw: _RawCall) -> None:
        if max(raw.response, len(self.usage.responses)) >= self.request.max_turns:
            raise _StoppedError(Outcome.TURN_LIMIT, "Codex reached the turn limit")

    def call_new(self, call_id: str, name: str, args: Event, deadline: float) -> Event:
        if len(self.calls) >= MAX_CALLS:
            raise _StoppedError(Outcome.TURN_LIMIT, "Codex reached the tool call limit")
        tool = self.tools.get(name)
        if tool is None:
            text, success = "tool unavailable for this role", False
        elif set(args) != set(tool.fields) or not all(isinstance(v, str) for v in args.values()):
            text, success = "invalid tool arguments", False
        else:
            text, success = self.execute_tool(call_id, name, args, tool, deadline)
        response = {"success": success, "contentItems": [{"type": "inputText", "text": text}]}
        self.calls[call_id] = response
        return response

    def execute_tool(
        self, call_id: str, name: str, args: Event, tool: Tool, deadline: float
    ) -> tuple[str, bool]:
        self.events.append(
            _message("assistant", type="tool_use", id=call_id, name=name, input=args)
        )
        text, success = _invoke(tool, args, deadline)
        self.events.append(
            _message(
                "user", type="tool_result", tool_use_id=call_id, content=text, is_error=not success
            )
        )
        return text, success


def _invoke(tool: Tool, args: Event, deadline: float) -> tuple[str, bool]:
    try:
        return call_before(lambda: tool.run(args, deadline), deadline), True
    except TimeoutError:
        raise
    except OSError, ValueError:
        return "tool could not access the requested resource", False


def _message(kind: str, **block: object) -> Event:
    return {"type": kind, "message": {"content": [block]}}


def _item_identity(item: Event) -> tuple[str, str]:
    kind = required_text(item.get("type"))
    if kind not in ALLOWED_ITEMS:
        raise ProtocolError("Codex exposed an unsupported turn capability")
    return required_text(item.get("id")), kind


def _check_scope(method: str, params: Event, thread: str, turn: str) -> None:
    if (method in TURN_NOTIFICATIONS or method == "turn/completed") and params.get(
        "threadId"
    ) != thread:
        raise ProtocolError("Codex event belongs to a different thread")
    if method in TURN_NOTIFICATIONS and params.get("turnId") != turn:
        raise ProtocolError("Codex event belongs to a different turn")


def _assistant_text(item: Event) -> str:
    text = item.get("text")
    if not isinstance(text, str):
        raise ProtocolError("invalid Codex assistant text")
    return text


def _is_limited(error: object) -> bool:
    if not isinstance(error, Mapping):
        return False
    info = error.get("codexErrorInfo")
    if isinstance(info, str):
        return info in LIMIT_ERRORS
    return isinstance(info, Mapping) and any(
        isinstance(detail, Mapping) and detail.get("httpStatusCode") == USAGE_LIMIT_STATUS
        for detail in info.values()
    )
