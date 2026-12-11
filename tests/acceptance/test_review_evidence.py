"""Acceptance: what research and its review spend. The reviewer judges a source on the
research session's recorded fetch and fetches only what falls short or is sampled; a
source confirmed at one tick is verified at the next; each research session states its
budget, carries its turn limit and records its counts; and a ticker feed given its
company file flags no rewrite for a story the file covers. Through `sp run`, on the fake
source, the fake `claude` and a fake clock."""

from __future__ import annotations

import json
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.filed import RESEARCH, read_filed
from tests.acceptance.conftest import World
from tests.acceptance.test_research import prompts, through
from tests.acceptance.world import at
from tests.stockpicker.cli.run_harness import LATER, Harness, Setup
from tests.stockpicker.pickers.fake_claude import FETCHES, PAGE, SEARCHES
from tests.stockpicker.runner.simulated import MEMBERS, TICKS

TURN_LIMIT = 25
"""Every product's turn limit in the simulated universe."""


def outputs(harness: Harness) -> list[dict[str, Any]]:
    """Every research output record, in the order they were filed."""
    return [
        json.loads(line)
        for name, content in harness.files().items()
        if name.startswith("research/")
        for line in content.decode().splitlines()
    ]


def output(harness: Harness, product: str, subject: str, tick: int) -> dict[str, Any]:
    """The one output of `product` for `subject` assembled at tick `tick`."""
    [found] = [
        record
        for record in outputs(harness)
        if (record["product"], record["subject"], record["instant"])
        == (product, subject, at(TICKS[tick - 1]))
    ]
    return found


def reviewed(harness: Harness, product: str, tick: int) -> dict[str, Any]:
    """The last reviewer prompt for `product` (such as `AAPL ticker feed`) at tick `tick`:
    its records by number and its items."""
    cutoff = f"The cutoff is\n{at(TICKS[tick - 1])}"
    [text] = [
        call["argv"][call["argv"].index("--print") + 1]
        for call in harness.claude.review_calls()
        if call["subject"] == product and cutoff in call["argv"][call["argv"].index("--print") + 1]
    ]
    rest = text.split("\nRecords:\n", 1)[1]
    records, items = rest.split("\n\nItems:\n", 1)
    return {
        "records": {row["record"]: row for row in json.loads(records)},
        "items": json.loads(items),
    }


def review_fetches(record: dict[str, Any]) -> int:
    return sum(s["fetches"] for s in record["sessions"] if s["purpose"] == "review")


def test_the_reviewer_judges_each_source_on_its_recorded_fetch_and_fetches_nothing(
    world: World,
) -> None:
    # A sampled item is fetched anyway: the report test in `test_research.py` proves it.
    harness = world()
    result = harness.at(LATER).run(*through(1))
    assert result.code == 0, result.err

    # The prompt gives each item the record of its URL: what the research session's own
    # fetch returned, showing the page's date and kind.
    day = (TICKS[0].date() - (TICKS[1] - TICKS[0])).isoformat()
    prompt = reviewed(harness, "AAPL ticker feed", 1)
    [item] = prompt["items"]
    assert (item["url"], item["published"], item["kind"], item["verified"], item["sample"]) == (
        "https://example.com/fact",
        day,
        "news",
        None,
        False,
    )
    record = prompt["records"][item["record"]]
    assert record["url"] == item["url"]
    assert record["text"] == PAGE.format(day=day)
    assert record["asked"] == "fake: the date"

    # With the default sample, none of these items is sampled: every one was judged on
    # its record, or as verified, and the reviewer fetched nothing.
    records = [r for r in outputs(harness) if r["verdicts"]]
    assert {(r["product"], r["subject"]) for r in records} == {
        ("market_feed", "market"),
        *((p, s) for p in ("ticker_feed", "company_file") for s in MEMBERS),
    }
    for one in records:
        verdicts = one["verdicts"]
        assert all(v["agreement"] is None for v in verdicts), one["subject"]
        assert all(v["checked"] in ("record", "verified") for v in verdicts), one["subject"]
        assert review_fetches(one) == 0
        [tally] = one["rounds"]
        assert (tally["sampled"], tally["fetched"]) == (0, 0)
        assert tally["recorded"] + tally["verified"] == tally["reviewed"] == len(verdicts)
    feed = output(harness, "ticker_feed", "AAPL", 1)
    assert [(v["checked"], v["source"], v["verdict"]) for v in feed["verdicts"]] == [
        ("record", "confirmed", "keep")
    ]
    assert review_fetches(feed) == 0
    assert [e["url"] for e in feed["evidence"]] == ["https://example.com/fact"]


def test_a_source_confirmed_at_one_tick_is_given_as_verified_at_the_next(world: World) -> None:
    # AAPL's second feed cites the page its first did, with the same date; MSFT's cites
    # it with the next day's.
    harness = world(Setup(research="AAPL ticker feed=product,older"))
    result = harness.at(LATER).run(*through(2))
    assert result.code == 0, result.err

    first = output(harness, "ticker_feed", "AAPL", 1)
    assert [(v["checked"], v["source"]) for v in first["verdicts"]] == [("record", "confirmed")]

    [item] = reviewed(harness, "AAPL ticker feed", 2)["items"]
    assert (item["verified"], item["record"], item["sample"]) == (at(TICKS[0]), None, False)
    second = output(harness, "ticker_feed", "AAPL", 2)
    assert [(v["checked"], v["source"], v["verified"]) for v in second["verdicts"]] == [
        ("verified", "confirmed", at(TICKS[0]))
    ]
    assert second["rounds"][0]["verified"] == 1
    assert review_fetches(second) == 0
    assert [len(s["items"]) for s in second["sections"]] == [1]

    # Another date on the same page is another source: checked again, on its record.
    [other] = reviewed(harness, "MSFT ticker feed", 2)["items"]
    assert (other["verified"], other["record"]) == (None, 1)
    msft = output(harness, "ticker_feed", "MSFT", 2)
    assert [(v["checked"], v["verified"]) for v in msft["verdicts"]] == [("record", None)]


def test_each_research_session_states_its_budget_carries_its_turn_limit_and_records_counts(
    world: World,
) -> None:
    # AAPL's first feed session hits its turn limit; the retry files the feed.
    harness = world(Setup(research="AAPL ticker feed=turn-limit,product"))
    result = harness.at(LATER).run(*through(1))
    assert result.code == 0, result.err

    calls = harness.claude.research_calls()
    assert len(calls) == 2 * len(MEMBERS) + 2
    for call in calls:
        argv = call["argv"]
        assert argv[argv.index("--max-turns") + 1] == str(TURN_LIMIT), call["subject"]
    for text in prompts(harness).values():
        assert "Your budget is 6 web searches and 6 web fetches" in text

    for one in outputs(harness):
        assert one["outcome"] == "saved", one["subject"]
        research = [s for s in one["sessions"] if s["purpose"] == "research"]
        review = [s for s in one["sessions"] if s["purpose"] == "review"]
        assert [(s["searches"], s["fetches"]) for s in research[-1:]] == [(SEARCHES, FETCHES)]
        assert all(s["searches"] == 0 for s in review)
    feed = output(harness, "ticker_feed", "AAPL", 1)
    stopped, done = (s for s in feed["sessions"] if s["purpose"] == "research")
    assert (stopped["outcome"], stopped["searches"], stopped["fetches"]) == ("turn-limit", 1, 0)
    assert (done["outcome"], done["searches"], done["fetches"]) == ("ok", SEARCHES, FETCHES)

    # The report lists the stopped session's counts beside the retry's.
    report = harness.sp("report").out
    sessions = report.index("research sessions")
    end = next((n for n in range(sessions, len(report)) if not report[n]), len(report))
    rows = [line.split() for line in report[sessions + 2 : end]]
    aapl = [at(TICKS[0]), "ticker_feed", "AAPL", "research", "1"]
    assert [*aapl, "1", "0", stopped["transcript"]] in rows
    assert [*aapl, "2", "1", done["transcript"]] in rows


def test_a_ticker_feed_given_its_company_file_flags_no_rewrite_for_a_story_it_covers(
    world: World,
) -> None:
    # Both second feeds are given their company file; MSFT's flags news it lacks.
    harness = world(Setup(research="MSFT ticker feed=product,flagged"))
    result = harness.at(LATER).run(*through(2))
    assert result.code == 0, result.err

    feeds = [
        call["argv"][call["argv"].index("--print") + 1]
        for call in harness.claude.research_calls()
        if call["subject"] == "AAPL ticker feed"
    ]
    first, second = sorted(feeds, key=lambda text: at(TICKS[1]) in text)
    assert "<company_file_events>" not in first
    events = second.split("<company_file_events>\n", 1)[1].split("\n</company_file_events>")[0]
    assert "fake: a fact" in events
    assert f"assembled for {at(TICKS[0])}" in second

    # The feed's record names the file it was given: the first tick's.
    given = output(harness, "ticker_feed", "AAPL", 2)
    assert output(harness, "ticker_feed", "AAPL", 1)["company_file"] is None
    file = read_filed(DataDir(harness.data), RESEARCH, given["company_file"])
    assert file == output(harness, "company_file", "AAPL", 1)
    assert given["flag"] == {"update": False, "reason": None}

    # The covered story rewrites nothing; the flagged news rewrites MSFT's file.
    researched = harness.claude.researched()
    assert researched.count(("AAPL company file", "product")) == 1
    assert researched.count(("MSFT company file", "product")) == 2
    trigger = output(harness, "company_file", "MSFT", 2)["trigger"]
    assert trigger == "the ticker feed flags it: fake: results are out."
    # The rewrite is told the flag's reason; a symbol's first file is told of none.
    files = prompts(harness)
    assert "<flagged_news>\nfake: results are out.\n</flagged_news>" in files["MSFT company file"]
    assert "<flagged_news>" not in files["AAPL company file"]
