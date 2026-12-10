from stockpicker.pickers.codex_usage import Usage
from stockpicker.pickers.session import Tokens


def test_cache_reads_and_writes_are_subsets_of_input() -> None:
    usage = Usage()
    usage.cumulative(
        {
            "inputTokens": 1000,
            "cachedInputTokens": 600,
            "cacheWriteInputTokens": 100,
            "outputTokens": 0,
        }
    )
    assert usage.tokens() == Tokens(300, 0, 100, 600)


def test_raw_counts_cover_a_response_before_its_cumulative_update() -> None:
    usage = Usage()
    first = {"inputTokens": 1000, "cachedInputTokens": 600, "outputTokens": 9}
    usage.response("first", first)
    usage.cumulative(first)
    usage.response("first", first)
    usage.response("second", {"inputTokens": 400, "cachedInputTokens": 0, "outputTokens": 2})
    assert usage.tokens() == Tokens(800, 11, None, 600)


def test_unavailable_input_and_an_explicit_zero_are_distinct() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 400, "outputTokens": 0, "cacheWriteInputTokens": True})
    assert usage.tokens() == Tokens(None, 0, None, None)
    usage.cumulative({"cachedInputTokens": 0})
    assert usage.tokens() + Tokens(1, 2, 3, 4) == Tokens(401, 2, None, 4)
