"""The reviewer's prompt, its verdicts, and what applying them drops."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from stockpicker.research.citations import Checked, Item, Kept, Source, check, sections
from stockpicker.research.evidence import Records
from stockpicker.research.products import NEWS
from stockpicker.research.review import (
    FETCH,
    OUTPUT,
    RECORD,
    TOOLS,
    VERIFIED,
    Given,
    Verdict,
    apply,
    attest_fetches,
    given,
    items_of,
    prompt,
    read_verdicts,
)
from stockpicker.research.review import (
    check as check_review,
)
from stockpicker.research.verified import Verified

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


EARLIER = datetime(2026, 11, 30, 13, 30, tzinfo=UTC)
NONE = Verified()


def checked() -> Checked:
    return check(sections(TEXT), (NEWS,), ("filing", "company", "news"), CUTOFF)


def test_the_reviewers_tools_are_web_fetch_and_file_tools_only() -> None:
    assert TOOLS == ("WebFetch", "Read", "Write")
    assert "WebSearch" not in TOOLS


RECORDS = Records(
    [
        {
            "url": "https://www.example.com/a/",
            "prompt": "Its publication date?",
            "text": "Published 2026-11-30 by Example News.",
        },
        {"url": "https://example.com/d", "text": "A company release of 2026-11-28 10:00 UTC."},
    ]
)


def test_the_prompt_numbers_the_items_the_mechanical_check_kept_with_their_sources() -> None:
    items = items_of(checked())
    assert [k.item.text.split(" ")[1] for k in items] == ["First.", "Second.", "Fourth."]
    task = prompt(
        "AAPL ticker feed", CUTOFF, ("filing", "news"), items, given(items, RECORDS, NONE)
    )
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


def listed_in(task: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A prompt's records and items."""
    head, items = task.split("\nItems:\n", 1)
    return json.loads(head.split("\nRecords:\n", 1)[1]), json.loads(items)


def test_the_prompt_gives_each_item_its_sources_record_or_says_it_has_none() -> None:
    items = items_of(checked())
    task = prompt("AAPL ticker feed", CUTOFF, ("news",), items, given(items, RECORDS, NONE))
    records, listed = listed_in(task)
    assert records == [
        {
            "record": 1,
            "url": "https://example.com/a",
            "asked": "Its publication date?",
            "text": "Published 2026-11-30 by Example News.",
        },
        {
            "record": 2,
            "url": "https://example.com/d",
            "asked": "",
            "text": "A company release of 2026-11-28 10:00 UTC.",
        },
    ]
    assert [(row["record"], row["verified"]) for row in listed] == [
        (1, None),
        (None, None),
        (2, None),
    ]
    assert [g.record is not None for g in given(items, RECORDS, NONE)] == [True, False, True]
    assert given(items, Records(), NONE) == [Given()] * 3
    nothing = prompt("AAPL ticker feed", CUTOFF, ("news",), items, [Given()] * 3)
    assert listed_in(nothing)[0] == []
    words = " ".join(task.split())
    assert "the number of its url's record, or null if it has none" in words
    assert "Only when its record is null, or does not show them, open the cited page" in words
    assert "`record` if on its record alone, `fetch` if you opened a page" in words
    assert "A text that only repeats a date or kind the question supplied does not show it" in words


def test_a_record_cited_by_several_items_is_listed_once_as_written() -> None:
    url = "https://example.com/a"
    items = [
        Kept(
            Item(NEWS, f"- {n}. [source: news 2026-11-30 {url}]"), Source("news", "2026-11-30", url)
        )
        for n in ("One", "Two")
    ]
    records = Records([{"url": url + "/", "text": "Société Générale, 30 novembre 2026"}])
    task = prompt("AAPL ticker feed", CUTOFF, ("news",), items, given(items, records, NONE))
    listed_records, listed = listed_in(task)
    assert listed_records == [
        {"record": 1, "url": url, "asked": "", "text": "Société Générale, 30 novembre 2026"}
    ]
    assert [row["record"] for row in listed] == [1, 1]
    assert task.count("Société Générale") == 1


def test_the_prompt_lets_a_filing_be_dated_by_its_filing_index_and_no_other_page() -> None:
    task = prompt("AAPL company file", CUTOFF, ("filing",), items_of(checked()), [Given()] * 3)
    words = " ".join(task.split())
    assert "its filing index then counts as showing it" in words
    assert "AAAAAAAAAA-BB-CCCCCC-index.htm" in words
    assert "any page the items do not cite but a cited filing's index" in words


def test_an_item_an_earlier_review_confirmed_is_given_as_verified_with_no_record() -> None:
    items = items_of(checked())
    first = items[0].source
    verified = Verified({("example.com/a", first.published, first.kind): EARLIER})
    givens = given(items, RECORDS, verified)
    assert givens == [
        Given(verified=EARLIER),
        Given(),
        Given("A company release of 2026-11-28 10:00 UTC."),
    ]
    records, listed = listed_in(prompt("AAPL ticker feed", CUTOFF, ("news",), items, givens))
    # Its record is not listed: no other item cites its URL.
    assert [row["record"] for row in records] == [1]
    assert [(row["record"], row["verified"]) for row in listed] == [
        (None, "2026-11-30T13:30:00Z"),
        (None, None),
        (1, None),
    ]
    words = " ".join(prompt("AAPL ticker feed", CUTOFF, ("news",), items, givens).split())
    assert "the instant an earlier review confirmed this same url, date and kind, or null" in words
    assert "Check the source of every item whose `verified` is null" in words
    assert (
        "An item whose `verified` is an instant and whose `sample` is false has its source "
        "confirmed already: do not open its page or check its source again. Write its "
        "source `confirmed`, checked `verified`, and judge only its wording."
    ) in words


def test_a_source_confirmed_under_another_url_date_or_kind_is_not_verified() -> None:
    items = items_of(checked())
    first = items[0].source
    for other in (
        ("example.com/a2", first.published, first.kind),
        ("example.com/a", "2026-11-29", first.kind),
        ("example.com/a", first.published, "filing"),
    ):
        assert given(items, RECORDS, Verified({other: EARLIER}))[0].verified is None


def verdicts(*rows: object) -> str:
    return json.dumps({"items": list(rows)})


def row(number: object, verdict: object = "keep", **extra: object) -> dict[str, object]:
    return {"id": number, "source": "confirmed", "checked": "fetch", "verdict": verdict, **extra}


def test_a_review_judges_every_item_once_with_its_source_verdict() -> None:
    text = verdicts(
        row(2, "drop", reason=" hindsight ", checked="record"),
        row(1),
        row(3, reason="ignored"),
    )
    givens = [Given(), Given("a record"), Given(verified=EARLIER)]
    assert read_verdicts(text, givens) == [
        Verdict(True, True, FETCH),
        Verdict(False, True, RECORD, "hindsight"),
        Verdict(True, True, FETCH),
    ]
    assert check_review(text, givens) == ()
    unconfirmed = verdicts(row(1, "drop", source="unconfirmed", reason="no date"))
    assert read_verdicts(unconfirmed, [Given("a record")]) == [
        Verdict(False, False, FETCH, "no date")
    ]
    taken = verdicts(row(1, "drop", checked="verified", reason="hindsight"))
    assert read_verdicts(taken, [Given(verified=EARLIER)]) == [
        Verdict(False, True, VERIFIED, "hindsight")
    ]
    assert Verdict(False, False, FETCH, "no date").to_data() == {
        "source": "unconfirmed",
        "checked": "fetch",
        "verdict": "drop",
        "agreement": None,
    }


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (None, "review.json is missing or not UTF-8 text"),
        (" \n", "review.json is missing or not UTF-8 text"),
        ("[1", "review.json is not valid JSON: "),
        ("[]", 'review.json is not an object with an "items" list'),
        ('{"items": 1}', 'review.json is not an object with an "items" list'),
        (verdicts(3), "review.json has an item that is not an object"),
        (verdicts(row("1")), "review.json has an item whose id is not a whole"),
        (verdicts(row(True)), "review.json has an item whose id is not a whole"),
        (verdicts(row(1, "maybe")), "review.json item 1 has the verdict 'maybe'"),
        (verdicts(row(1, "drop")), "review.json drops item 1 without a reason"),
        (verdicts(row(1, "drop", reason="  ")), "review.json drops item 1 without a reason"),
        (
            verdicts(row(1, source=None)),
            "review.json item 1 has the source None, not 'confirmed' or 'unconfirmed'",
        ),
        (
            verdicts(row(1, source="yes")),
            "review.json item 1 has the source 'yes', not 'confirmed' or 'unconfirmed'",
        ),
        (
            verdicts(row(1, checked="memory")),
            "review.json item 1 was checked by 'memory', not 'record', 'fetch' or 'verified'",
        ),
        (verdicts(row(1, checked=None)), "review.json item 1 was checked by None"),
        (
            verdicts(row(1, source="unconfirmed")),
            "review.json keeps item 1 without confirming its source",
        ),
        (verdicts(row(1), row(1)), "review.json judges item 1 twice"),
        (
            verdicts(row(1)),
            "review.json must judge each of the items 1 to 3 once: missing [2, 3]",
        ),
        (
            verdicts(row(1), row(2), row(3), row(5)),
            "review.json must judge each of the items 1 to 3 once: unknown [5]",
        ),
        (
            verdicts(row(1, checked="record"), row(2, checked="record"), row(3)),
            "review.json judges items [2] on a record, which they were not given",
        ),
        (
            verdicts(row(1), row(2, checked="verified"), row(3)),
            "review.json judges items [2] as verified, which they were not given",
        ),
        (
            verdicts(row(1), row(2), row(3, checked="record")),
            "review.json judges items [3] on a record, which they were not given",
        ),
        (
            verdicts(
                row(1), row(2), row(3, "drop", reason="x", checked="verified", source="unconfirmed")
            ),
            "review.json takes item 3 as verified without confirming its source",
        ),
    ],
)
def test_a_review_that_does_not_judge_every_item_once_is_a_problem(
    text: str | None, problem: str
) -> None:
    givens = [Given("a record"), Given(), Given(verified=EARLIER)]
    found = read_verdicts(text, givens)
    assert isinstance(found, str)
    assert found.startswith(problem)
    assert check_review(text, givens) == (found,)


def test_applying_a_review_drops_the_flagged_items_after_the_mechanical_drops() -> None:
    first = checked()
    keep, drop = Verdict(True, True, RECORD), Verdict(False, True, FETCH, "wording")
    done = apply(first, [keep, drop, keep])
    assert [k.item.text.split(" ")[0:2] for k in done.items(NEWS)] == [
        ["-", "First."],
        ["-", "Fourth."],
    ]
    assert [(d.item.text.split(" ")[1], d.reason) for d in done.drops] == [
        ("Third,", "the source is undated"),
        ("Second.", "the reviewer flagged it: wording"),
    ]
    assert apply(first, [keep] * 3).drops == first.drops
    assert apply(first, [Verdict(False, False, FETCH, "a")] * 3).items(NEWS) == ()


SAMPLED = Given("a record", sampled=True)


def test_the_prompt_marks_a_sampled_item_and_asks_whether_its_page_agrees() -> None:
    items = items_of(checked())
    givens = [SAMPLED, Given(), Given(verified=EARLIER, sampled=True)]
    task = prompt("AAPL ticker feed", CUTOFF, ("news",), items, givens)
    records, listed = listed_in(task)
    # A sampled item still comes with its evidence, to be compared with the page.
    assert [row["text"] for row in records] == ["a record"]
    assert [(row["record"], row["verified"] is None, row["sample"]) for row in listed] == [
        (1, True, True),
        (None, True, False),
        (None, False, True),
    ]
    words = " ".join(task.split())
    assert "and of every item whose `sample` is true" in words
    assert "Whatever its record or `verified` says, open its cited page with web fetch" in words
    assert "checked `fetch`" in words
    for value in ("`agrees`", "`disagrees`", "`unknown`", "Add `difference`"):
        assert value in words


def test_a_sampled_item_is_fetched_and_says_whether_its_page_agrees() -> None:
    text = verdicts(
        row(1, agreement="disagrees", difference=" the page says 29 November. "),
        row(2, "drop", reason="no page", source="unconfirmed", agreement="unknown"),
        row(3, agreement="agrees", difference="ignored"),
        # Another item's agreement is not asked for, and not kept.
        row(4, agreement="nonsense"),
    )
    givens = [SAMPLED, SAMPLED, Given(verified=EARLIER, sampled=True), Given()]
    assert read_verdicts(text, givens) == [
        Verdict(True, True, FETCH, agreement="disagrees", difference="the page says 29 November."),
        Verdict(False, False, FETCH, "no page", agreement="unknown"),
        Verdict(True, True, FETCH, agreement="agrees"),
        Verdict(True, True, FETCH),
    ]
    assert Verdict(True, True, FETCH, agreement="agrees").to_data()["agreement"] == "agrees"


@pytest.mark.parametrize(
    ("judged", "problem"),
    [
        (
            row(1, checked="record", agreement="agrees"),
            "review.json judges sampled items [1] without a fetch",
        ),
        (
            row(1, checked="verified", agreement="agrees"),
            "review.json judges sampled items [1] without a fetch",
        ),
        (row(1), "review.json sampled item 1 has the agreement None, not 'agrees', "),
        (row(1, agreement="yes"), "review.json sampled item 1 has the agreement 'yes'"),
        (row(1, agreement=["agrees"]), "review.json sampled item 1 has the agreement ['agrees']"),
        (row(1, agreement="disagrees"), "review.json says item 1 disagrees without the difference"),
        (
            row(1, agreement="disagrees", difference="  "),
            "review.json says item 1 disagrees without the difference",
        ),
    ],
)
def test_a_sampled_item_judged_without_a_fetch_or_an_agreement_is_a_problem(
    judged: dict[str, object], problem: str
) -> None:
    givens = [Given("a record", verified=EARLIER, sampled=True)]
    found = read_verdicts(verdicts(judged), givens)
    assert isinstance(found, str)
    assert found.startswith(problem)


def test_a_successful_fetch_of_the_cited_edgar_index_can_attest_a_filing() -> None:
    root = "https://www.sec.gov/Archives/edgar/data/1000000/000100000026000001/"
    filing = Source("filing", "2026-11-30", root + "report.htm")
    item = Kept(Item("News", "A fact in the filing"), filing)
    verdict = Verdict(True, True, FETCH, agreement="agrees")
    missing = Records([{"url": root + "unrelated.htm", "text": "another report"}])
    (dropped,) = attest_fetches([item], [verdict], missing)
    assert not dropped.confirmed
    assert not dropped.keep
    assert dropped.agreement == "unknown"
    index = Records([{"url": root + "0001000000-26-000001-index.htm", "text": "filing date"}])
    assert attest_fetches([item], [verdict], index) == [verdict]
