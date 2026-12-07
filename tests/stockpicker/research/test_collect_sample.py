"""The sample: items fetched anyway, and the disagreements their output records, with the
fake `claude` writing each product and review."""

from dataclasses import replace
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.research.collect import collect_products
from stockpicker.research.outputs import FAILED, REJECTED, SAVED
from tests.stockpicker.pickers.fake_claude import DIFFERENCE, PAGE
from tests.stockpicker.research.test_collect import (
    AAPL,
    CUTOFF,
    FEEDS,
    NEXT,
    SOURCE,
    fake,
    tally,
    tick,
)
from tests.stockpicker.research.test_collect_verified import listed

TEXT = "- fake: a fact [source: news 2026-11-30 https://example.com/fact]"
RECORD = PAGE.format(day="2026-11-30")


def test_a_sampled_item_is_fetched_and_a_disagreement_is_recorded_on_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, review=f"{FEEDS[1]}=disagree")
    products = collect_products(DataDir(data_dir), tick(one_in=1))
    feed = products.tickers[AAPL].record
    # The fresh fetch confirmed the source, so the item stays; the record is not hidden.
    assert feed["outcome"] == SAVED
    assert feed["rounds"] == [tally(1, 0, on_record=0, fetched=1, recorded=1, sampled=1)]
    assert [(v["checked"], v["agreement"]) for v in feed["verdicts"]] == [("fetch", "disagrees")]
    assert feed["disagreements"] == [
        {
            "round": 1,
            "section": "News",
            "text": TEXT,
            **SOURCE,
            "record": RECORD,
            "verified": None,
            "difference": DIFFERENCE,
            "source": "confirmed",
            "verdict": "keep",
        }
    ]
    reviewer = feed["sessions"][-1]
    assert (reviewer["purpose"], reviewer["fetches"]) == ("review", 1)
    (items,) = listed(claude, FEEDS[1])
    assert [(item["record"], item["sample"]) for item in items] == [(1, True)]
    # A page that agrees records nothing.
    assert products.market is not None
    assert products.market.record["disagreements"] == []
    assert {v["agreement"] for v in products.market.record["verdicts"]} == {"agrees"}


def test_a_sampled_verified_source_is_fetched_again_under_another_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=product,older",
        review=f"{FEEDS[1]}=keep,disagree",
    )
    data = DataDir(data_dir)
    collect_products(data, tick())
    # The share is not part of the verified-source match: the first tick's confirmation,
    # under no sample, still verifies the source; sampled, it is fetched all the same.
    feed = collect_products(data, tick(NEXT, one_in=1)).tickers[AAPL].record
    # Given as verified, and judged by a fetch because it was sampled.
    assert feed["rounds"] == [{**tally(1, 0, on_record=0, fetched=1, sampled=1), "verified": 1}]
    verified = format_instant(CUTOFF)
    assert [(d["record"], d["verified"]) for d in feed["disagreements"]] == [(None, verified)]
    (_, items) = listed(claude, FEEDS[1])
    assert [(i["verified"], i["sample"]) for i in items] == [(verified, True)]
    assert [s["fetches"] for s in feed["sessions"] if s["purpose"] == "review"] == [1]


def test_a_disagreement_found_in_the_second_round_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    # The first round loses its item and is run again; the second's sampled one disagrees.
    fake(tmp_path, monkeypatch, review=f"{FEEDS[1]}=drop-all,disagree")
    feed = collect_products(DataDir(data_dir), tick(one_in=1)).tickers[AAPL].record
    assert [d["round"] for d in feed["disagreements"]] == [2]
    assert [r["sampled"] for r in feed["rounds"]] == [1, 1]


def test_a_disagreement_of_a_round_that_was_run_again_survives_a_failed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    # The researcher's four dropped items make round 1 lossy; its one sampled item
    # disagrees. Round 2's reviewer gives no usable verdict.
    fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=mostly-dropped",
        review=f"{FEEDS[1]}=disagree,bad",
    )
    feed = collect_products(DataDir(data_dir), tick(one_in=1)).tickers[AAPL].record
    assert (feed["outcome"], feed["verdicts"]) == (FAILED, [])
    assert [d["round"] for d in feed["disagreements"]] == [1]


def test_a_rejected_output_keeps_its_disagreements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=mostly-dropped",
        review=f"{FEEDS[1]}=disagree",
    )
    feed = collect_products(DataDir(data_dir), tick(one_in=1)).tickers[AAPL].record
    assert feed["outcome"] == REJECTED
    assert [d["round"] for d in feed["disagreements"]] == [1, 2]


def test_another_share_makes_another_output_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    collect_products(data, tick())
    calls = len(claude.research_calls())
    at = tick()
    again = collect_products(data, replace(at, settings=replace(at.settings, sample_one_in=7)))
    assert len(claude.research_calls()) == calls + 3  # the feeds; the files stand
    assert again.market is not None
    assert again.market.record["settings"]["reviewer"]["sample_one_in"] == 7
