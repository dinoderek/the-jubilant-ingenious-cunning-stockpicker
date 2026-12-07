"""Sources an earlier review confirmed, given to later reviews as verified, with the fake
`claude` writing each product and review."""

import json
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.research.collect import collect_products
from tests.stockpicker.pickers.fake_claude import PAGE
from tests.stockpicker.pickers.fake_claude_install import FakeClaude
from tests.stockpicker.research.test_collect import (
    AAPL,
    CUTOFF,
    FEEDS,
    FILES,
    NEXT,
    SOURCE,
    fake,
    records_given,
    tally,
    tick,
)

VERIFIED = format_instant(CUTOFF)


def listed(claude: FakeClaude, subject: str) -> list[list[dict[str, Any]]]:
    """The items of each reviewer prompt for `subject`, in the order they ran."""
    return [
        json.loads(call["argv"][call["argv"].index("--print") + 1].split("\nItems:\n", 1)[1])
        for call in claude.review_calls()
        if call["subject"] == subject
    ]


def test_a_source_confirmed_at_one_tick_is_given_as_verified_at_the_next_and_not_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    # The AAPL feed cites the same page and date at both ticks; the market feed cites a
    # page dated the day before each cutoff, so a new date at the second.
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=product,older")
    data = DataDir(data_dir)
    first = collect_products(data, tick()).tickers[AAPL].record
    assert first["verdicts"][0]["checked"] == "record"
    second = collect_products(data, tick(NEXT))
    feed = second.tickers[AAPL].record
    assert feed["rounds"] == [tally(1, 0, on_record=0, verified=1)]
    assert feed["verdicts"] == [
        {
            "section": "News",
            **SOURCE,
            "source": "confirmed",
            "checked": "verified",
            "verdict": "keep",
            "agreement": None,
            "verified": VERIFIED,
        }
    ]
    reviewer = feed["sessions"][-1]
    assert (reviewer["purpose"], reviewer["fetches"]) == ("review", 0)
    # Given as verified, with no record, though its researcher fetched the page again.
    assert feed["evidence"] == [
        {"url": SOURCE["url"], "prompt": "fake: the date", "text": PAGE.format(day="2026-11-30")}
    ]
    (_, again) = listed(claude, FEEDS[1])
    assert [(item["record"], item["verified"]) for item in again] == [(None, VERIFIED)]
    assert second.market is not None
    market = second.market.record
    assert {v["checked"] for v in market["verdicts"]} == {"record"}
    assert market["rounds"][0]["verified"] == 0


def test_a_company_files_review_sees_its_ticks_feeds_confirmations_and_a_feeds_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    # Every product of the tick cites the same page and date.
    claude = fake(tmp_path, monkeypatch)
    products = collect_products(DataDir(data_dir), tick())
    page = PAGE.format(day="2026-11-30")
    for subject in FEEDS:
        (call,) = (c for c in claude.review_calls() if c["subject"] == subject)
        assert records_given(call["argv"]) == [page] * call["items"]
        (items,) = listed(claude, subject)
        assert all(item["verified"] is None for item in items)
    for subject in FILES:
        (items,) = listed(claude, subject)
        assert all((item["record"], item["verified"]) == (None, VERIFIED) for item in items)
    aapl = products.company_files[AAPL].record
    assert {(v["checked"], v["verified"]) for v in aapl["verdicts"]} == {("verified", VERIFIED)}
    assert [s["fetches"] for s in aapl["sessions"] if s["purpose"] == "review"] == [0]
