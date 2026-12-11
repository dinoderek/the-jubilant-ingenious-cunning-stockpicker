"""The tool calls a session made, read from provider events.

Claude reports each call as a `tool_use` block of an assistant message, with
its `id`, `name` and `input`, and its result as a `tool_result` block of a later
user message, naming the call's id. `tool_calls` pairs the two, in the order the
calls were made: a call reported twice is kept once, and one with no result, as
when the session ended first, has none. A result's text is its content's text,
whether the content is a string or a list of blocks. Codex's adapter emits
the same blocks from dispatch and tool execution. Raw protocol events and
assistant text are ignored.

`counts` is what a research output's session summary records: how many web
searches and web fetches the session made, whatever their results.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

SEARCH, FETCH = "WebSearch", "WebFetch"


@dataclass(frozen=True)
class ToolCall:
    """One tool call: its id, tool name and input, its result's text (None without a
    result), and whether the result was an error."""

    id: str
    name: str
    input: Mapping[str, Any]
    result: str | None = None
    error: bool = False


def tool_calls(events: Sequence[Mapping[str, Any]]) -> list[ToolCall]:
    """The session's tool calls, each with its result, in the order they were made."""
    calls: dict[str, ToolCall] = {}
    results: dict[str, tuple[str, bool]] = {}
    for kind, block in _blocks(events):
        if kind == "assistant" and block.get("type") == "tool_use":
            call = _call(block)
            if call is not None:
                calls.setdefault(call.id, call)
        elif kind == "user" and block.get("type") == "tool_result":
            key = block.get("tool_use_id")
            if isinstance(key, str) and key not in results:
                results[key] = (_text(block.get("content")), block.get("is_error") is True)
    return [
        replace(c, result=results[c.id][0], error=results[c.id][1]) if c.id in results else c
        for c in calls.values()
    ]


def counts(events: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """How many web searches and web fetches the session made, as record data."""
    names = [call.name for call in tool_calls(events)]
    return {"searches": names.count(SEARCH), "fetches": names.count(FETCH)}


def _blocks(events: Sequence[Mapping[str, Any]]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each content block of each message event, with the event's type."""
    for event in events:
        if "method" in event:
            continue
        message = event.get("message")
        content = message.get("content") if isinstance(message, Mapping) else None
        if not isinstance(content, list):
            continue
        kind = str(event.get("type"))
        for block in content:
            if isinstance(block, Mapping):
                yield kind, block


def _call(block: Mapping[str, Any]) -> ToolCall | None:
    key, name, given = block.get("id"), block.get("name"), block.get("input")
    if not isinstance(key, str) or not isinstance(name, str):
        return None
    return ToolCall(key, name, given if isinstance(given, Mapping) else {})


def _text(content: Any) -> str:
    """A tool result's text: the string itself, or its text blocks joined by newlines."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    texts = [b.get("text") for b in content if isinstance(b, Mapping) and b.get("type") == "text"]
    return "\n".join(t for t in texts if isinstance(t, str))
