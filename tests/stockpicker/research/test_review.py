"""The reviewer's prompt, its verdicts, and what applying them drops."""

import json
from datetime import UTC, datetime

import pytest

from stockpicker.research.citations import Checked, check, sections
from stockpicker.research.products import NEWS
from stockpicker.research.review import (
    OUTPUT,
    TOOLS,
    Verdict,
    apply,
    items_of,
    prompt,
    read_verdicts,
)
from stockpicker.research.review import (
    check as check_review,
)

CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
TEXT = """\
# AAPL ticker feed

## News

- First. [source: news 2026-11-30 https://example.com/a]
- Second. [source: filing 2026-11-29 https://example.com/b]
- Third, undated. [source: news https://example.com/c]
- Fourth. [source: company 2026-11-28T10:00Z https://example.com/d]

## Company file update

Update: no.
"""


def checked() -> Checked:
    return check(sections(TEXT), (NEWS,), ("filing", "company", "news"), CUTOFF)


def test_the_reviewers_tools_are_web_fetch_and_file_tools_only() -> None:
    assert TOOLS == ("WebFetch", "Read", "Write")
    assert "WebSearch" not in TOOLS


def test_the_prompt_numbers_the_items_the_mechanical_check_kept_with_their_sources() -> None:
    items = items_of(checked())
    assert [k.item.text.split(" ")[1] for k in items] == ["First.", "Second.", "Fourth."]
    task = prompt("AAPL ticker feed", CUTOFF, ("filing", "news"), items)
    assert "The cutoff is\n2026-12-01T13:30:00Z" in task
    assert "Product: AAPL ticker feed" in task
    assert "`filing`: a company filing" in task
    assert "`company`" not in task
    assert f"the file `{OUTPUT}`" in task
    listed = json.loads(task.split("\nItems:\n", 1)[1])
    assert [(row["id"], row["section"], row["kind"]) for row in listed] == [
        (1, "News", "news"),
        (2, "News", "filing"),
        (3, "News", "company"),
    ]
    assert listed[2]["published"] == "2026-11-28T10:00Z"
    assert listed[2]["url"] == "https://example.com/d"
    assert listed[0]["text"].startswith("- First.")


def test_the_prompt_lets_a_filing_be_dated_by_its_filing_index_and_no_other_page() -> None:
    task = " ".join(prompt("AAPL company file", CUTOFF, ("filing",), items_of(checked())).split())
    assert "its filing index then counts as showing it" in task
    assert "AAAAAAAAAA-BB-CCCCCC-index.htm" in task
    assert "any page the items do not cite but a cited filing's index" in task


def verdicts(*rows: object) -> str:
    return json.dumps({"items": list(rows)})


def test_a_review_judges_every_item_once() -> None:
    text = verdicts(
        {"id": 2, "verdict": "drop", "reason": " hindsight "},
        {"id": 1, "verdict": "keep"},
        {"id": 3, "verdict": "keep", "reason": "ignored"},
    )
    assert read_verdicts(text, 3) == [Verdict(True), Verdict(False, "hindsight"), Verdict(True)]
    assert check_review(text, 3) == ()


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (None, "review.json is missing or not UTF-8 text"),
        (" \n", "review.json is missing or not UTF-8 text"),
        ("[1", "review.json is not valid JSON: "),
        ("[]", 'review.json is not an object with an "items" list'),
        ('{"items": 1}', 'review.json is not an object with an "items" list'),
        (verdicts(3), "review.json has an item that is not an object"),
        (
            verdicts({"id": "1", "verdict": "keep"}),
            "review.json has an item whose id is not a whole",
        ),
        (
            verdicts({"id": True, "verdict": "keep"}),
            "review.json has an item whose id is not a whole",
        ),
        (verdicts({"id": 1, "verdict": "maybe"}), "review.json item 1 has the verdict 'maybe'"),
        (verdicts({"id": 1, "verdict": "drop"}), "review.json drops item 1 without a reason"),
        (
            verdicts({"id": 1, "verdict": "drop", "reason": "  "}),
            "review.json drops item 1 without a reason",
        ),
        (
            verdicts({"id": 1, "verdict": "keep"}, {"id": 1, "verdict": "keep"}),
            "review.json judges item 1 twice",
        ),
        (
            verdicts({"id": 1, "verdict": "keep"}),
            "review.json must judge each of the items 1 to 2 once: missing [2]",
        ),
        (
            verdicts(
                {"id": 1, "verdict": "keep"},
                {"id": 2, "verdict": "keep"},
                {"id": 5, "verdict": "keep"},
            ),
            "review.json must judge each of the items 1 to 2 once: unknown [5]",
        ),
    ],
)
def test_a_review_that_does_not_judge_every_item_once_is_a_problem(
    text: str | None, problem: str
) -> None:
    found = read_verdicts(text, 2)
    assert isinstance(found, str)
    assert found.startswith(problem)
    assert check_review(text, 2) == (found,)


def test_applying_a_review_drops_the_flagged_items_after_the_mechanical_drops() -> None:
    first = checked()
    done = apply(first, [Verdict(True), Verdict(False, "wording"), Verdict(True)])
    assert [k.item.text.split(" ")[0:2] for k in done.items(NEWS)] == [
        ["-", "First."],
        ["-", "Fourth."],
    ]
    assert [(d.item.text.split(" ")[1], d.reason) for d in done.drops] == [
        ("Third,", "the source is undated"),
        ("Second.", "the reviewer flagged it: wording"),
    ]
    assert apply(first, [Verdict(True)] * 3).drops == first.drops
    assert apply(first, [Verdict(False, "a")] * 3).items(NEWS) == ()
