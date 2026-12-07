"""Reading a session's tool calls, and its web searches and fetches, from its events."""

from typing import Any

from stockpicker.research.toolcalls import FETCH, SEARCH, ToolCall, counts, tool_calls


def use(key: str, name: str, **given: Any) -> dict[str, Any]:
    block = {"type": "tool_use", "id": key, "name": name, "input": given}
    return {"type": "assistant", "message": {"id": f"msg_{key}", "content": [block]}}


def answer(key: str, content: Any, **extra: Any) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": key, "content": content, **extra}
    return {"type": "user", "message": {"role": "user", "content": [block]}}


PAGE = "Published 2026-11-30 by Example News. Apple said..."
EVENTS: list[dict[str, Any]] = [
    {"type": "system", "subtype": "init", "model": "m"},
    use("a", SEARCH, query="apple news"),
    use("b", FETCH, url="https://example.com/a", prompt="the date"),
    answer("a", "Links: ..."),
    answer("b", [{"type": "text", "text": PAGE}, {"type": "image"}, {"type": "text", "text": "!"}]),
    use("c", FETCH, url="https://example.com/b"),
    answer("c", "Request failed with status code 404", is_error=True),
    use("d", "Write", file_path="ticker-feed.md", content="..."),
    {"type": "result", "subtype": "success", "is_error": False},
]


def test_each_call_is_paired_with_its_result_in_the_order_made() -> None:
    assert tool_calls(EVENTS) == [
        ToolCall("a", SEARCH, {"query": "apple news"}, "Links: ...", False),
        ToolCall("b", FETCH, {"url": "https://example.com/a", "prompt": "the date"}, PAGE + "\n!"),
        ToolCall(
            "c",
            FETCH,
            {"url": "https://example.com/b"},
            "Request failed with status code 404",
            True,
        ),
        ToolCall("d", "Write", {"file_path": "ticker-feed.md", "content": "..."}, None, False),
    ]


def test_searches_and_fetches_are_counted_whatever_their_results() -> None:
    assert counts(EVENTS) == {"searches": 1, "fetches": 2}
    assert counts([]) == {"searches": 0, "fetches": 0}


def test_a_call_reported_twice_is_kept_once_and_odd_blocks_are_skipped() -> None:
    odd: list[dict[str, Any]] = [
        use("a", SEARCH, query="x"),
        use("a", SEARCH, query="x"),
        answer("a", "first"),
        answer("a", "again"),
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": FETCH}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "z", "name": 1}]}},
        {"type": "assistant", "message": {"content": ["text", {"type": "text", "text": "hi"}]}},
        {"type": "assistant", "message": {"content": "plain"}},
        {"type": "assistant", "message": "nothing"},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "lost"}]}},
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": "q", "name": FETCH, "input": "?"}]},
        },
        answer("q", {"unexpected": True}),
    ]
    assert tool_calls(odd) == [
        ToolCall("a", SEARCH, {"query": "x"}, "first", False),
        ToolCall("q", FETCH, {}, "", False),
    ]


def test_a_tool_result_in_an_assistant_message_is_not_a_result() -> None:
    misplaced = {"type": "assistant", "message": answer("a", "x")["message"]}
    assert tool_calls([use("a", SEARCH, query="x"), misplaced]) == [
        ToolCall("a", SEARCH, {"query": "x"})
    ]
