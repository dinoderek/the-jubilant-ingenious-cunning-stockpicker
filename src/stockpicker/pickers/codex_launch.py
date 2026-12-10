"""Start Codex with only harness-supplied tools and the existing CLI subscription."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from stockpicker.pickers.codex_stdio import MAX_EVENT, ProtocolError, call_before, obj
from stockpicker.pickers.session_process import signal_group

BINARY = "codex"
PROVIDER = "openai"
PROVIDER_FLAGS = (
    "-c",
    'forced_login_method="chatgpt"',
    "-c",
    'chatgpt_base_url="https://chatgpt.com/backend-api/"',
)
DISABLED_FEATURES = (
    "apps",
    "browser_use",
    "code_mode",
    "code_mode_only",
    "computer_use",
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
FLAGS: dict[str, Any] = {
    "agents.enabled": False,
    "analytics.enabled": False,
    "history.persistence": "none",
    "include_apps_instructions": False,
    "include_collaboration_mode_instructions": False,
    "include_environment_context": False,
    "include_permissions_instructions": False,
    "project_doc_max_bytes": 0,
    "model_post_turn_compact_threshold_percent": 0,
    "tools.update_plan.enabled": False,
    "tools.experimental_request_user_input.enabled": False,
    "web_search": "disabled",
    "features.skip_host_skill_discovery": True,
    **{f"features.{name}": False for name in DISABLED_FEATURES},
}


class UnsupportedModelError(Exception):
    """The configured model is absent or unavailable to this CLI."""


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    return {
        name: environ[name] for name in ("HOME", "PATH", "TMPDIR", "CODEX_HOME") if name in environ
    }


@contextmanager
def process_group(
    argv: Sequence[str], root: Path, stderr: IO[bytes], *, output: IO[bytes] | None = None
) -> Iterator[subprocess.Popen[bytes]]:
    with subprocess.Popen(
        argv,
        cwd=root,
        env=environment(os.environ),
        stdin=subprocess.PIPE if output is None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if output is None else output,
        stderr=stderr,
        start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            signal_group(process.pid, signal.SIGKILL)
            process.wait()


def _cli_json(root: Path, stderr: IO[bytes], deadline: float, *args: str) -> Any:
    with tempfile.TemporaryFile(dir=root) as output:
        with process_group([BINARY, *args], root, stderr, output=output) as process:
            # Observe the exit while its PID still identifies our process group.
            status = call_before(
                lambda: os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT), deadline
            )
        if status is None or status.si_code != os.CLD_EXITED or status.si_status != 0:
            raise ProtocolError(f"Codex setup failed ({args[0]})")
        output.seek(0)
        data = output.read(MAX_EVENT + 1)
        if len(data) > MAX_EVENT:
            raise ProtocolError(f"Codex setup output exceeded its size limit ({args[0]})")
        return json.loads(data)


def _catalog(root: Path, stderr: IO[bytes], deadline: float, model: str, effort: str) -> Path:
    catalog = obj(_cli_json(root, stderr, deadline, "debug", "models", "--bundled"))
    models = catalog.get("models")
    if not isinstance(models, list):
        raise ProtocolError("invalid Codex catalog")
    selected = next((obj(row) for row in models if obj(row).get("slug") == model), None)
    if selected is None:
        raise UnsupportedModelError(f"configured model {model!r} is absent from the Codex catalog")
    levels = selected.get("supported_reasoning_levels")
    if not isinstance(levels, list) or not any(
        obj(level).get("effort") == effort for level in levels
    ):
        raise ProtocolError("the configured reasoning effort is unavailable for this Codex model")
    selected.update(
        tool_mode=None,
        apply_patch_tool_type=None,
        experimental_supported_tools=[],
        supports_search_tool=False,
    )
    path = root / "catalog.json"
    path.write_text(json.dumps({"models": [selected]}), encoding="utf-8")
    return path


def launch_args(
    root: Path, stderr: IO[bytes], deadline: float, model: str, effort: str
) -> list[str]:
    catalog = _catalog(root, stderr, deadline, model, effort)
    flags = {
        **FLAGS,
        "model_catalog_json": str(catalog),
        "sqlite_home": str(root),
        "model_auto_compact_token_limit": 2**62,
        "model_provider": PROVIDER,
    }
    argv = [BINARY, "app-server", "--stdio", "--strict-config", *PROVIDER_FLAGS]
    for name, value in flags.items():
        argv.extend(("-c", f"{name}={json.dumps(value)}"))
    servers = _cli_json(root, stderr, deadline, "mcp", "list", "--json")
    if not isinstance(servers, list):
        raise ProtocolError("invalid Codex MCP configuration")
    for server in servers:
        if obj(server).get("enabled") is True:
            argv.extend(("-c", _disabled_mcp(server)))
    return argv


def _disabled_mcp(server: dict[str, Any]) -> str:
    name, transport = server.get("name"), obj(server.get("transport")).get("type")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ProtocolError("unsupported Codex MCP server name")
    endpoints = {"stdio": 'command="/usr/bin/false"', "streamable_http": 'url="http://127.0.0.1:1"'}
    if transport not in endpoints:
        raise ProtocolError("unsupported Codex MCP transport")
    return f"mcp_servers.{name}={{{endpoints[transport]},enabled=false}}"
