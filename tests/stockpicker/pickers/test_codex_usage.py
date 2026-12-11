import pytest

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
    assert usage.tokens() == Tokens(None, 0, None, 0)
    usage.cumulative({"inputTokens": 400, "cachedInputTokens": 0})
    assert usage.tokens() + Tokens(1, 2, 3, 4) == Tokens(401, 2, 3, 4)


def test_partial_raw_responses_keep_observed_counts_without_mixing_input_scopes() -> None:
    usage = Usage()
    usage.response("first", {"inputTokens": 320, "cachedInputTokens": 200, "outputTokens": 0})
    usage.response("first", {"cacheWriteInputTokens": 20})
    usage.response("partial", {"inputTokens": 80, "outputTokens": 7})
    usage.response("another", {"cachedInputTokens": 30, "outputTokens": 3})
    assert usage.tokens() == Tokens(100, 10, 20, 230)

    usage.cumulative({"inputTokens": 450, "cachedInputTokens": 240, "outputTokens": 12})
    assert usage.tokens() == Tokens(190, 12, 20, 240)


def test_a_partial_update_does_not_erase_fresh_input_from_an_earlier_snapshot() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 1_000, "cachedInputTokens": 600, "outputTokens": 9})
    usage.cumulative({"inputTokens": 1_400, "outputTokens": 11})
    assert usage.tokens() == Tokens(400, 11, None, 600)


def test_partial_snapshots_keep_previously_measured_fresh_input_with_cache_writes() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10})
    usage.cumulative({"inputTokens": 200, "cachedInputTokens": 30})
    usage.cumulative({"inputTokens": 300})
    assert usage.tokens() == Tokens(70, None, 10, 30)


def test_cumulative_writes_are_subtracted_once_from_complete_raw_input() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10})
    usage.response("first", {"inputTokens": 100, "cachedInputTokens": 20})
    usage.response("second", {"inputTokens": 100})
    assert usage.tokens() == Tokens(70, None, 10, 20)

    usage.response("second", {"cachedInputTokens": 20})
    assert usage.tokens() == Tokens(150, None, 10, 40)


def test_writes_without_input_do_not_revise_an_earlier_cumulative_input_snapshot() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10})
    usage.cumulative({"cacheWriteInputTokens": 30})
    assert usage.tokens() == Tokens(70, None, 30, 20)
    usage.cumulative({"inputTokens": 130, "cachedInputTokens": 20, "cacheWriteInputTokens": 30})
    assert usage.tokens() == Tokens(80, None, 30, 20)


def test_writes_without_input_do_not_revise_earlier_raw_input() -> None:
    usage = Usage()
    usage.response(
        "first", {"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10}
    )
    usage.response(
        "second", {"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 0}
    )
    usage.cumulative({"cacheWriteInputTokens": 30})
    assert usage.tokens() == Tokens(150, None, 30, 40)


def test_a_cumulative_input_delta_reconciles_counts_from_disjoint_raw_responses() -> None:
    usage = Usage()
    prior = {"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10}
    usage.cumulative({**prior, "outputTokens": 5})
    usage.response("second", {**prior, "cacheWriteInputTokens": 30, "outputTokens": 3})
    usage.cumulative({"inputTokens": 200, "cachedInputTokens": 40})
    assert usage.tokens() == Tokens(120, 8, 40, 40)

    usage.response(
        "third",
        {"inputTokens": 50, "cachedInputTokens": 5, "cacheWriteInputTokens": 0, "outputTokens": 1},
    )
    assert usage.tokens() == Tokens(165, 9, 40, 45)


def test_overlapping_writes_of_uncertain_scope_do_not_define_all_fresh_input() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10})
    usage.response(
        "second", {"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 30}
    )
    usage.cumulative({"inputTokens": 200, "cachedInputTokens": 50})
    assert usage.tokens() == Tokens(70, None, 30, 50)


def test_a_raw_response_after_an_established_boundary_counts_without_a_final_snapshot() -> None:
    usage = Usage()
    first = {"inputTokens": 100, "cachedInputTokens": 20}
    usage.response("first", first)
    usage.cumulative({**first, "cacheWriteInputTokens": 10, "outputTokens": 5})
    usage.response("second", {"outputTokens": 3})
    assert usage.tokens() == Tokens(70, 8, 10, 20)

    usage.response(
        "second", {"inputTokens": 80, "cachedInputTokens": 10, "cacheWriteInputTokens": 5}
    )
    assert usage.tokens() == Tokens(135, 8, 15, 30)


def test_later_raw_writes_do_not_change_fresh_input_when_coverage_is_uncertain() -> None:
    usage = Usage()
    usage.cumulative({"inputTokens": 100, "cachedInputTokens": 20, "outputTokens": 5})
    usage.response(
        "second", {"inputTokens": 80, "cachedInputTokens": 10, "cacheWriteInputTokens": 5}
    )
    assert usage.tokens() == Tokens(65, 5, 5, 20)


@pytest.mark.parametrize("corroborated", [False, True])
def test_raw_corroboration_does_not_hide_fresh_input_after_a_verified_delta(
    corroborated: bool,
) -> None:
    usage = Usage()
    first = {"inputTokens": 100, "cachedInputTokens": 20, "cacheWriteInputTokens": 10}
    if corroborated:
        usage.response("first", first)
    usage.cumulative(first)
    usage.cumulative({**first, "inputTokens": 200, "cachedInputTokens": 40, "outputTokens": 5})
    usage.response("third", {"inputTokens": 100, "cachedInputTokens": 20, "outputTokens": 3})
    usage.cumulative({"inputTokens": 300, "cachedInputTokens": 60, "outputTokens": 8})
    assert usage.tokens() == Tokens(230, 8, 10, 60)
