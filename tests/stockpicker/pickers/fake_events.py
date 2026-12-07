"""The stream-json events the fake `claude` (`tests.stockpicker.pickers.fake_claude`)
prints, as the real CLI reports them: messages, tool calls, results and its limits."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

USAGE = {
    "input_tokens": 120,
    "output_tokens": 30,
    "cache_creation_input_tokens": 400,
    "cache_read_input_tokens": 900,
}


def emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def result(is_error: bool = False, **extra: Any) -> dict[str, Any]:
    subtype = "error" if is_error else "success"
    return {"type": "result", "subtype": subtype, "is_error": is_error, "usage": USAGE, **extra}


def assistant(text: str, **extra: Any) -> dict[str, Any]:
    message = {"id": "msg_fake", "role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": {**message, "usage": USAGE}, **extra}


def finish(text: str) -> int:
    emit(assistant(text))
    emit(result(result=text))
    return 0


def use(name: str, given: dict[str, Any], content: str = "", error: bool = False) -> None:
    """Reports one tool call and its result, as the CLI does."""
    key = f"toolu_fake_{name}_{time.monotonic_ns()}"
    call = {"type": "tool_use", "id": key, "name": name, "input": given}
    emit({"type": "assistant", "message": {"id": f"msg_{key}", "content": [call]}})
    answer = {"type": "tool_result", "tool_use_id": key, "content": content, "is_error": error}
    emit({"type": "user", "message": {"role": "user", "content": [answer]}})


def searched(searches: int) -> None:
    for n in range(searches):
        use("WebSearch", {"query": f"fake query {n}"}, "fake: links")


def fetched(url: str, content: str, error: bool = False) -> None:
    use("WebFetch", {"url": url, "prompt": "fake: the date"}, content, error)


def usage_limit() -> int:
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1796922000}
    emit({"type": "rate_limit_event", "rate_limit_info": info})
    emit(assistant("You've hit your limit", error="rate_limit"))
    emit(result(is_error=True, api_error_status=429, result="You've hit your limit"))
    return 1


def turn_limit() -> int:
    searched(1)
    emit(result(is_error=True, subtype="error_max_turns", num_turns=2))
    return 1
