"""Bounded JSON-RPC driver for the Codex live contract, with private evidence."""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from tests.live.codex_tools import FixtureTools, definitions

MODEL = "gpt-6-luna"
EFFORT = "low"
INSTRUCTIONS = "Work only on the synthetic fixture requested by the user."
TIMEOUT = 65
FLAGS: dict[str, Any] = {
    "agents.enabled": False,
    "history.persistence": "none",
    "include_environment_context": False,
    "include_permissions_instructions": False,
    "project_doc_max_bytes": 0,
    "tools.update_plan.enabled": False,
    "tools.experimental_request_user_input.enabled": False,
    "web_search": "disabled",
    "analytics.enabled": False,
}
DISABLED_FEATURES = (
    "apps",
    "code_mode",
    "code_mode_only",
    "current_time_reminder",
    "deferred_executor",
    "goals",
    "hooks",
    "image_generation",
    "memories",
    "multi_agent_v2",
    "plugins",
    "request_permissions_tool",
    "send_message_to_user_async",
    "shell_tool",
    "sleep_tool",
    "token_budget",
    "tool_search",
    "tool_suggest",
    "view_image",
)
PRIVATE_METHODS = {"account/read", "account/rateLimits/read"}


def cli_environment() -> dict[str, str]:
    return {
        name: value
        for name in ("HOME", "PATH", "TMPDIR", "CODEX_HOME")
        if (value := os.environ.get(name)) is not None
    }


def cli_json(root: Path, *args: str) -> Any:
    result = subprocess.run(
        ["codex", *args],
        cwd=root,
        env=cli_environment(),
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return json.loads(result.stdout)


def launch_args(root: Path, mock_url: str | None = None) -> list[str]:
    catalog = cli_json(root, "debug", "models", "--bundled")
    model = next(row for row in catalog["models"] if row["slug"] == MODEL)
    # Keep the requested provider model and narrow the local catalog's tool defaults.
    model.update(
        tool_mode=None,
        apply_patch_tool_type=None,
        experimental_supported_tools=[],
        supports_search_tool=False,
    )
    catalog_file = root / "catalog.json"
    catalog_file.write_text(json.dumps({"models": [model]}), encoding="utf-8")
    flags = {
        **FLAGS,
        **{f"features.{name}": False for name in DISABLED_FEATURES},
        "features.skip_host_skill_discovery": True,
        "model_catalog_json": str(catalog_file),
        "sqlite_home": str(root),
    }
    provider = ["-c", 'model_provider="openai"']
    if mock_url:
        # A local receiver inspects the real CLI's requests under the same tool controls.
        provider = [
            "-c",
            'model_provider="fixture"',
            "-c",
            f'model_providers.fixture={{name="Fixture",base_url={json.dumps(mock_url)},'
            'wire_api="responses",requires_openai_auth=false,request_max_retries=0}',
        ]
    argv = ["codex", "app-server", "--stdio", "--strict-config", *provider]
    for name, value in flags.items():
        argv.extend(("-c", f"{name}={json.dumps(value)}"))
    for item in cli_json(root, "mcp", "list", "--json"):
        if item["enabled"]:
            argv.extend(("-c", disabled_mcp(item)))
    return argv


def disabled_mcp(item: dict[str, Any]) -> str:
    name = item["name"]
    assert re.fullmatch(r"[A-Za-z0-9_-]+", name), "unsupported MCP configuration name"
    transport = item["transport"]["type"]
    assert transport in {"stdio", "streamable_http"}, "unknown MCP transport"
    endpoint = 'command="/usr/bin/false"' if transport == "stdio" else 'url="http://127.0.0.1:1"'
    return f"mcp_servers.{name}={{{endpoint},enabled=false}}"


class AppServer:
    def __init__(self, process: subprocess.Popen[str], evidence: Path) -> None:
        self.process = process
        self.evidence = evidence
        self.queue: queue.Queue[str | None] = queue.Queue()
        self.sequence = 0
        self.private: set[int] = set()
        self.events: list[dict[str, Any]] = []
        self.deadline = time.monotonic() + TIMEOUT
        threading.Thread(target=self.read_lines, daemon=True).start()

    def read_lines(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.queue.put(line)
        self.queue.put(None)

    def send(self, msg: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(msg) + "\n")
        self.process.stdin.flush()

    def record(self, line: str) -> None:
        with self.evidence.open("a", encoding="utf-8") as trace:
            trace.write(line)

    def receive(self) -> dict[str, Any]:
        remaining = self.deadline - time.monotonic()
        assert remaining > 0, "Codex protocol deadline expired"
        try:
            line = self.queue.get(timeout=remaining)
        except queue.Empty as error:
            raise TimeoutError("Codex stopped responding") from error
        assert line is not None, f"Codex exited; see {self.evidence.parent / 'stderr.log'}"
        event: dict[str, Any] = json.loads(line)
        method = event.get("method", "")
        private_response = not method and event.get("id") in self.private
        if not private_response and not method.startswith("account/"):
            self.record(line)
            self.events.append(event)
        return event

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.sequence += 1
        request = self.sequence
        if method in PRIVATE_METHODS:
            self.private.add(request)
        self.send({"id": request, "method": method, "params": params})
        while True:
            reply = self.receive()
            if reply.get("id") == request and "method" not in reply:
                assert "result" in reply, f"{method} failed: {reply.get('error')}"
                result: dict[str, Any] = reply["result"]
                return result

    def initialize(self) -> None:
        self.rpc(
            "initialize",
            {
                "clientInfo": {"name": "stockpicker_contract", "version": "0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        self.send({"method": "initialized"})

    def require_subscription(self) -> None:
        account = self.rpc("account/read", {"refreshToken": False})["account"]
        assert account, "Requires ChatGPT sign-in"
        assert account["type"] == "chatgpt", "Requires ChatGPT sign-in"
        limits = self.rpc("account/rateLimits/read", {})
        assert limits.get("ordinaryUsageAllowed") is True, "Included subscription usage unavailable"

    def thread(self, tools: FixtureTools, provider: str) -> str:
        self.deadline = time.monotonic() + TIMEOUT
        self.record(json.dumps({"requestedModel": MODEL, "requestedEffort": EFFORT}) + "\n")
        result = self.rpc(
            "thread/start",
            {
                "model": MODEL,
                "modelProvider": provider,
                "allowProviderModelFallback": False,
                "config": {"model_reasoning_effort": EFFORT},
                "serviceTier": "default",
                "approvalPolicy": "never",
                "sandbox": "read-only",
                "cwd": str(tools.workspace),
                "ephemeral": True,
                "environments": [],
                "selectedCapabilityRoots": [],
                "baseInstructions": INSTRUCTIONS,
                "developerInstructions": "",
                "dynamicTools": definitions(),
                "experimentalRawEvents": True,
            },
        )
        assert (result["model"], result["reasoningEffort"], result["modelProvider"]) == (
            MODEL,
            EFFORT,
            provider,
        )
        assert result["thread"]["ephemeral"]
        assert result["instructionSources"] == []
        thread_id: str = result["thread"]["id"]
        inventory = self.rpc("mcpServerStatus/list", {"threadId": thread_id, "limit": 100})
        assert inventory["nextCursor"] is None
        for server in inventory["data"]:
            assert server["runtimeStatus"] == "disabled", server["name"]
            assert server["tools"] == {}, server["name"]
        return thread_id

    def turn(self, thread_id: str, text: str, tools: FixtureTools) -> str:
        checkpoint = len(self.events)
        start = self.rpc(
            "turn/start",
            {
                "threadId": thread_id,
                "environments": [],
                "input": [{"type": "text", "text": text, "textElements": []}],
            },
        )
        turn_id = start["turn"]["id"]
        pending = deque(self.events[checkpoint:])
        while True:
            msg = pending.popleft() if pending else self.receive()
            method = msg.get("method")
            params = msg.get("params", {})
            if method == "item/tool/call":
                assert params["threadId"] == thread_id
                assert params["turnId"] == turn_id
                if len(tools.calls) >= 8:
                    self.send(
                        {
                            "id": "interrupt",
                            "method": "turn/interrupt",
                            "params": {"threadId": thread_id, "turnId": turn_id},
                        }
                    )
                    return "call-limit"
                result = tools.call(params["tool"], params["arguments"])
                response = result.response()
                self.record(json.dumps({"toolResult": response, "callId": params["callId"]}) + "\n")
                self.send({"id": msg["id"], "result": response})
            elif "id" in msg and method:
                raise AssertionError(f"unexpected app-server request: {method}")
            if method == "turn/completed" and params["turn"]["id"] == turn_id:
                status: str = params["turn"]["status"]
                return status


@contextmanager
def app_server(root: Path, mock_url: str | None = None) -> Iterator[AppServer]:
    root.mkdir(mode=0o700)
    with (
        (root / "stderr.log").open("w", encoding="utf-8") as stderr,
        subprocess.Popen(
            launch_args(root, mock_url),
            cwd=root,
            env=cli_environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            start_new_session=True,
        ) as process,
    ):
        try:
            client = AppServer(process, root / "protocol.jsonl")
            client.initialize()
            yield client
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
