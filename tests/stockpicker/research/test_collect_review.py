"""One tick's research products, through review: the reviewer's evidence, its verdicts
and the rounds they decide, with the fake `claude` writing each product and review."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import Agent
from stockpicker.core.datadir import DataDir
from stockpicker.research.bar import NO_FILE
from stockpicker.research.collect import Products, collect_products
from stockpicker.research.outputs import FAILED, REFUSED, REJECTED, SAVED
from tests.stockpicker.pickers.fake_claude import PAGE
from tests.stockpicker.research.test_collect import (
    AAPL,
    FEEDS,
    MSFT,
    fake,
    records_given,
    subjects,
    tally,
    tick,
)


def test_the_reviewer_fetches_only_the_pages_the_researcher_has_no_record_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=unfetched")
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    # The failed fetch left no record; the other, fetched as another form of its cited
    # URL, is matched to it.
    page = PAGE.format(day="2026-11-30")
    assert feed["evidence"] == [
        {"url": "https://www.example.com/fact2/", "prompt": "fake: the date", "text": page}
    ]
    (call,) = (c for c in claude.review_calls() if c["subject"] == FEEDS[1])
    assert records_given(call["argv"]) == [None, page]
    assert feed["rounds"] == [tally(2, 0, on_record=1, fetched=1)]
    assert [(v["url"], v["checked"]) for v in feed["verdicts"]] == [
        ("https://example.com/fact", "fetch"),
        ("https://example.com/fact2", "record"),
    ]
    reviewer = feed["sessions"][-1]
    assert (reviewer["purpose"], reviewer["fetches"]) == ("review", 1)


def test_a_source_the_reviewer_could_not_confirm_is_dropped_and_recorded_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(tmp_path, monkeypatch, research="AAPL ticker feed=pair", review=f"{FEEDS[1]}=unconfirmed")
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    assert [d["reason"] for d in feed["drops"]] == [
        "the reviewer flagged it: fake: the page shows no date"
    ]
    assert [(v["source"], v["checked"], v["verdict"]) for v in feed["verdicts"]] == [
        ("unconfirmed", "fetch", "drop"),
        ("confirmed", "record", "keep"),
    ]
    assert feed["rounds"] == [tally(2, 1, on_record=1, fetched=1, recorded=2)]


def test_a_reviewer_claiming_a_record_it_was_not_given_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=unfetched",
        review=f"{FEEDS[1]}=on-record,keep",
    )
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    assert feed["outcome"] == SAVED
    reviews = [s for s in feed["sessions"] if s["purpose"] == "review"]
    assert [s["problems"] for s in reviews] == [
        ["review.json judges items [1] on a record, which they were not given"],
        [],
    ]


def test_the_reviewer_drops_what_it_flags_and_a_loss_of_half_or_less_keeps_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=pair",
        review="AAPL ticker feed=drop-first",
    )
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    assert feed["outcome"] == SAVED
    assert [i["text"] for i in feed["sections"][0]["items"]] == [
        "- fake: a fact 2 [source: news 2026-11-30 https://example.com/fact2]"
    ]
    assert feed["drops"] == [
        {
            "section": "News",
            "text": "- fake: a fact [source: news 2026-11-30 https://example.com/fact]",
            "reason": "the reviewer flagged it: fake: hindsight wording",
        }
    ]
    assert feed["rounds"] == [tally(2, 1, on_record=2)]
    assert [(v["url"], v["source"], v["verdict"]) for v in feed["verdicts"]] == [
        ("https://example.com/fact", "confirmed", "drop"),
        ("https://example.com/fact2", "confirmed", "keep"),
    ]
    assert subjects(claude).count("AAPL ticker feed") == 1
    reviewed = [call["items"] for call in claude.review_calls() if call["subject"] == FEEDS[1]]
    assert reviewed == [2]


def test_an_output_that_loses_more_than_half_is_run_again_once_from_a_fresh_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, review="AAPL ticker feed=drop-all,keep")
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    assert feed["outcome"] == SAVED
    assert feed["drops"] == []
    assert [(s["purpose"], s["round"]) for s in feed["sessions"]] == [
        ("research", 1),
        ("review", 1),
        ("research", 2),
        ("review", 2),
    ]
    assert feed["rounds"] == [
        tally(1, 1, on_record=1),
        tally(1, 0, on_record=1),
    ]
    assert subjects(claude).count("AAPL ticker feed") == 2
    assert [item["text"] for item in feed["sections"][0]["items"]] == [
        "- fake: a fact [source: news 2026-11-30 https://example.com/fact]"
    ]


def test_a_second_loss_of_more_than_half_records_the_output_as_rejected_and_serves_no_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, review="AAPL ticker feed=drop-all")
    data = DataDir(data_dir)
    products = collect_products(data, tick())
    feed = products.tickers[AAPL]
    record = feed.record
    assert (record["outcome"], record["sections"], record["flag"]) == (REJECTED, [], None)
    assert record["error"] == "it lost 1 of the 1 items it wrote, more than half"
    assert record["text"] is not None
    assert [d["reason"] for d in record["drops"]] == [
        "the reviewer flagged it: fake: hindsight wording"
    ]
    assert len(record["sessions"]) == 4
    assert not feed.saved
    assert subjects(claude).count("AAPL ticker feed") == 2
    # The gap does not block the package: the rest is saved, and AAPL's file is written
    # because it has none.
    assert products.tickers[MSFT].saved
    assert products.company_files[AAPL].record["trigger"] == NO_FILE
    calls = len(claude.research_calls()) + len(claude.review_calls())
    collect_products(data, tick())
    assert len(claude.research_calls()) + len(claude.review_calls()) == calls


def test_a_product_the_mechanical_check_gutted_is_run_again_and_rejected_without_a_reviewer_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=mostly-dropped")
    feed = collect_products(DataDir(data_dir), tick()).tickers[AAPL].record
    assert feed["outcome"] == REJECTED
    assert feed["error"] == "it lost 4 of the 5 items it wrote, more than half"
    assert len(feed["drops"]) == 4
    # Each round's one surviving item still went to the reviewer.
    assert [c["items"] for c in claude.review_calls() if c["subject"] == "AAPL ticker feed"] == [
        1,
        1,
    ]


def test_a_reviewer_that_cannot_judge_every_item_fails_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=pair",
        review="AAPL ticker feed=bad,partial",
    )
    data = DataDir(data_dir)
    feed = collect_products(data, tick()).tickers[AAPL].record
    assert (feed["outcome"], feed["sections"], feed["flag"]) == (FAILED, [], None)
    assert feed["error"] == (
        "the reviewer: review.json must judge each of the items 1 to 2 once: missing [2]"
    )
    reviews = [s for s in feed["sessions"] if s["purpose"] == "review"]
    assert [s["problems"] for s in reviews] == [
        ["review.json is not valid JSON: Expecting value: line 1 column 1 (char 0)"],
        ["review.json must judge each of the items 1 to 2 once: missing [2]"],
    ]


def test_a_refused_reviewer_refuses_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(tmp_path, monkeypatch)
    at = tick()
    agents = {**at.settings.agents, "reviewer": Agent("claude-unknown-1", "low", timedelta(1), 0)}
    at = replace(at, settings=replace(at.settings, agents=agents))
    feed = collect_products(DataDir(data_dir), at).tickers[AAPL].record
    assert feed["outcome"] == REFUSED
    assert feed["error"].startswith("the reviewer: refused by the cutoff guard: ")
    assert feed["sections"] == []


def test_the_usage_limit_in_a_reviewer_files_nothing_so_a_later_collection_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, review="Market feed=usage-limit,keep")
    data = DataDir(data_dir)
    assert collect_products(data, tick(concurrency=1)) == Products(None, {}, {}, halted=True)
    assert claude.reviewed() == [("Market feed", "usage-limit")]
    assert subjects(claude) == ["Market feed"]
    resumed = collect_products(data, tick(concurrency=1))
    assert resumed.market is not None
    assert resumed.market.saved
    assert sorted(resumed.company_files) == [AAPL, MSFT]
