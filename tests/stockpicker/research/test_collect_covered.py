"""What a collection tells each ticker feed about its symbol's company file, with the fake
`claude` writing the products."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.research.bar import NO_FILE
from stockpicker.research.collect import collect_products
from stockpicker.research.outputs import SAVED, Output, OutputKey, file_output
from stockpicker.research.products import (
    COMPANY_FILE,
    COMPANY_SECTIONS,
    MATERIAL_EVENTS,
)
from tests.stockpicker.pickers.fake_claude_install import FakeClaude
from tests.stockpicker.research.test_collect import AAPL, CUTOFF, MSFT, NEXT, fake, tick

REASON = "fake: results are out."
KEPT = "- A deal was agreed. [source: news 2026-11-30 https://example.com/deal]"
DROPPED = "- A rumour with no source."


def company_file(data: DataDir, at: datetime) -> Output:
    """Files an AAPL company file assembled for `at`, each section's item naming it."""
    url = "https://example.com/deal"
    source = {"kind": "news", "published": "2026-11-30", "url": url}
    sections: list[dict[str, Any]] = [
        {
            "heading": heading,
            "items": [
                {
                    "text": KEPT if heading == MATERIAL_EVENTS else f"- {heading} of {at}",
                    "source": source,
                }
            ],
        }
        for heading in COMPANY_SECTIONS
    ]
    key = OutputKey("small", at, at - timedelta(days=1), COMPANY_FILE, AAPL, {})
    record = {
        "outcome": SAVED,
        "text": f"{KEPT}\n{DROPPED}",
        "sections": sections,
        "drops": [{"section": MATERIAL_EVENTS, "text": DROPPED, "reason": "no source"}],
        "bar": [],
    }
    return file_output(data, key, record)


def task(claude: FakeClaude, subject: str) -> str:
    (call,) = (c for c in claude.research_calls() if c["subject"] == subject)
    argv: list[str] = call["argv"]
    return argv[argv.index("--print") + 1]


def test_a_ticker_feed_is_given_the_company_file_before_its_cutoff_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    earlier = company_file(data, CUTOFF)
    # One filed for this tick's own cutoff, as a collection resumed after it would find.
    company_file(data, NEXT)
    products = collect_products(data, tick(NEXT))

    told = task(claude, "AAPL ticker feed")
    assert "assembled for 2026-12-01T13:30:00Z" in " ".join(told.split())
    assert f"<company_file_events>\n{KEPT}\n</company_file_events>" in told
    # The section as served: neither the file's other sections nor what review dropped.
    assert DROPPED not in told
    assert "Business profile of" not in told
    assert products.tickers[AAPL].record["company_file"] == earlier.pointer

    # MSFT has no company file: its feed is told of none.
    assert "<company_file_events>" not in task(claude, "MSFT ticker feed")
    assert products.tickers[MSFT].record["company_file"] is None
    assert products.market is not None
    assert products.market.record["company_file"] is None
    assert "<company_file_events>" not in task(claude, "Market feed")
    assert products.company_files[MSFT].record["company_file"] is None


def test_the_next_ticks_feed_is_given_the_file_this_tick_wrote_whatever_its_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=product,bad;MSFT company file=crash,crash,product",
    )
    data = DataDir(data_dir)
    first = collect_products(data, tick())
    assert [first.tickers[s].record["company_file"] for s in (AAPL, MSFT)] == [None, None]
    later = collect_products(data, tick(NEXT))
    aapl = later.tickers[AAPL].record
    # A failed feed records what it was given too.
    assert (aapl["outcome"], aapl["company_file"]) == ("failed", first.company_files[AAPL].pointer)
    # A company file that failed is no file to tell a feed about.
    assert later.tickers[MSFT].record["company_file"] is None
    told = [c["argv"] for c in claude.research_calls() if c["subject"] == "AAPL ticker feed"]
    served = first.company_files[AAPL].body(MATERIAL_EVENTS)
    assert served in told[-1][told[-1].index("--print") + 1]


def test_a_company_file_rewritten_on_its_feeds_flag_is_told_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    research = "AAPL ticker feed=flagged;MSFT ticker feed=flagged"
    claude = fake(tmp_path, monkeypatch, research=research)
    data = DataDir(data_dir)
    company_file(data, CUTOFF)
    products = collect_products(data, tick(NEXT))

    told = task(claude, "AAPL company file")
    assert f"<flagged_news>\n{REASON}\n</flagged_news>" in told
    trigger = products.company_files[AAPL].record["trigger"]
    assert trigger == f"the ticker feed flags it: {REASON}"
    # MSFT has no file: its first is written for that, and told of no flag.
    assert "<flagged_news>" not in task(claude, "MSFT company file")
    assert products.company_files[MSFT].record["trigger"] == NO_FILE
