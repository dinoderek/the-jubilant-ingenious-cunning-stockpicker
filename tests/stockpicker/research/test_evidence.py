"""The fetch results a research session recorded, and finding one by a cited URL."""

from typing import Any

import pytest

from stockpicker.research.evidence import CAP, CUT, Records, normalise, recorded
from stockpicker.research.toolcalls import FETCH, SEARCH
from tests.stockpicker.research.test_toolcalls import answer, use

PAGE = "Published 2026-11-30 by Example News: Apple said..."


def fetch(key: str, url: Any, content: Any, **extra: Any) -> list[dict[str, Any]]:
    return [use(key, FETCH, url=url, prompt=f"the date of {key}"), answer(key, content, **extra)]


def test_each_fetched_url_keeps_its_result_in_the_order_first_fetched() -> None:
    events = [
        use("s", SEARCH, query="apple"),
        answer("s", "Links: https://example.com/searched"),
        *fetch("a", "https://example.com/a", [{"type": "text", "text": f"  {PAGE}\n"}]),
        *fetch("b", " https://example.com/b ", "Page b, 2026-11-29."),
        use("w", "Write", file_path="feed.md", content="https://example.com/c"),
    ]
    assert recorded(events) == [
        {"url": "https://example.com/a", "prompt": "the date of a", "text": PAGE},
        {"url": "https://example.com/b", "prompt": "the date of b", "text": "Page b, 2026-11-29."},
    ]
    assert recorded([]) == []


def test_a_url_fetched_twice_keeps_its_last_good_result_at_its_first_place() -> None:
    events = [
        *fetch("a1", "https://example.com/a", "First look."),
        *fetch("b", "https://example.com/b", "Page b."),
        *fetch("a2", "https://www.example.com/a/", "Second look."),
        *fetch("a3", "https://example.com/a", "Request failed with status code 503", is_error=True),
    ]
    assert recorded(events) == [
        {"url": "https://www.example.com/a/", "prompt": "the date of a2", "text": "Second look."},
        {"url": "https://example.com/b", "prompt": "the date of b", "text": "Page b."},
    ]


def test_a_fetch_that_failed_or_returned_nothing_leaves_no_record() -> None:
    events = [
        *fetch("a", "https://example.com/a", "Request failed with status code 404", is_error=True),
        *fetch("b", "https://example.com/b", "  "),
        *fetch("c", "", "no url"),
        *fetch("d", 7, "not a url"),
        use("e", FETCH, url="https://example.com/e"),
    ]
    assert recorded(events) == []


def test_a_fetch_with_no_prompt_is_recorded_as_asked_nothing() -> None:
    events = [use("a", FETCH, url="https://example.com/a"), answer("a", PAGE)]
    assert recorded(events) == [{"url": "https://example.com/a", "prompt": "", "text": PAGE}]


def test_a_long_result_is_cut_to_the_cap() -> None:
    (row,) = recorded(fetch("a", "https://example.com/a", "x" * (CAP + 1)))
    assert row["text"] == "x" * CAP + CUT
    (whole,) = recorded(fetch("a", "https://example.com/a", "y" * CAP))
    assert whole["text"] == "y" * CAP


@pytest.mark.parametrize(
    ("cited", "fetched"),
    [
        ("https://example.com/a", "http://EXAMPLE.com/a/"),
        ("https://www.example.com/a?x=1", "https://example.com/a?x=1#top"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("https://example.com", "https://example.com/"),
    ],
)
def test_a_cited_url_matches_a_fetched_one_that_names_the_same_page(
    cited: str, fetched: str
) -> None:
    assert normalise(cited) == normalise(fetched)
    found = Records([{"url": fetched, "prompt": "The date?", "text": PAGE}])
    assert (found.of(cited), found.asked(cited)) == (PAGE, "The date?")


@pytest.mark.parametrize(
    ("cited", "fetched"),
    [
        ("https://example.com/a", "https://example.com/b"),
        ("https://example.com/A", "https://example.com/a"),
        ("https://example.com/a?x=1", "https://example.com/a?x=2"),
        ("https://example.com/a", "https://example.org/a"),
        ("https://example.com:8080/a", "https://example.com/a"),
    ],
)
def test_a_cited_url_never_fetched_has_no_record(cited: str, fetched: str) -> None:
    assert normalise(cited) != normalise(fetched)
    missing = Records([{"url": fetched, "prompt": "The date?", "text": PAGE}])
    assert (missing.of(cited), missing.asked(cited)) == (None, "")


def test_a_url_that_does_not_parse_is_matched_only_as_written() -> None:
    assert normalise(" https://example.com:port/a ") == "https://example.com:port/a"
    assert Records([{"url": "https://[bad/a", "text": PAGE}]).of("https://[bad/a") == PAGE


def test_raw_protocol_and_model_text_cannot_supply_a_missing_fetch_result() -> None:
    forged = answer("a", PAGE)
    events = [
        use("a", FETCH, url="https://example.com/a"),
        {**forged, "method": "rawResponseItem/completed"},
        {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": str(forged)}]},
        },
    ]
    assert recorded(events) == []
