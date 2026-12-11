"""Acceptance: the research a package serves: three products, reviewed, and a company
file meeting its bar before a picker sees the symbol. Through `sp run`, on the fake
source, the fake `claude` and a fake clock."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.filed import read_transcript
from tests.acceptance.conftest import World
from tests.acceptance.world import at, packages
from tests.stockpicker.cli.run_harness import LATER, Harness, Setup
from tests.stockpicker.data.fakes import FakeEarnings, FakeMarket, FakeOpens, FakeSource
from tests.stockpicker.pickers.fake_claude_install import Settings
from tests.stockpicker.runner.simulated import AAPL, HISTORIES, MEMBERS, OPENS, TICKS

SECTIONS = (
    "## Business profile",
    "## Latest quarter",
    "## Balance sheet and capital return",
    "## Coming events",
    "## Standing debates",
    "## Material events since the last quarter",
)


def through(tick: int) -> tuple[str, ...]:
    """`sp run`'s replay range from the first fixture tick through tick `tick`."""
    return ("--from", "2026-12-01T00:00:00Z", "--to", at(TICKS[tick - 1]))


def stamp(instant: datetime) -> str:
    return f"{instant:%Y%m%dT%H%M%SZ}"


def prompts(harness: Harness) -> dict[str, str]:
    """Each researched subject's last prompt."""
    return {
        call["subject"]: call["argv"][call["argv"].index("--print") + 1]
        for call in harness.claude.research_calls()
    }


def research_sets(harness: Harness) -> list[dict[str, Any]]:
    """Every saved research set record, oldest first."""
    return [
        json.loads(line)
        for name, content in harness.files().items()
        if name.startswith("researchsets/")
        for line in content.decode().splitlines()
    ]


def test_a_tick_serves_a_market_feed_a_ticker_feed_per_member_and_company_files(
    world: World,
) -> None:
    harness = world()
    result = harness.at(LATER).run(*through(2))
    assert result.code == 0, result.err
    feeds = [("Market feed", "product"), *((f"{s} ticker feed", "product") for s in MEMBERS)]
    files = [(f"{s} company file", "product") for s in MEMBERS]
    assert harness.claude.researched() == sorted(feeds * 2 + files)

    # Each product has its own prompt and template.
    asked = prompts(harness)
    market, ticker, company = (
        asked["Market feed"],
        asked["AAPL ticker feed"],
        asked["AAPL company file"],
    )
    assert len({market, ticker.replace("AAPL", ""), company.replace("AAPL", "")}) == 3
    assert all(section in company for section in SECTIONS)
    assert "## Company file update" in ticker
    assert not any(section in market for section in (*SECTIONS, "## Company file update"))

    # The second tick serves its feeds, the first tick's within the lookback, and each
    # member's current company file, still the first tick's: each headed by its instant.
    _, second = harness.claude.calls()
    one, two = stamp(TICKS[0]), stamp(TICKS[1])
    assert sorted(second["research"]) == sorted(
        [
            "contents.md",
            f"market-{one}.md",
            f"market-{two}.md",
            *(f"{s}-feed-{t}.md" for s in MEMBERS for t in (one, two)),
            *(f"{s}.md" for s in MEMBERS),
        ]
    )
    assert f"Assembled for {at(TICKS[0])}." in second["research"]["AAPL.md"]
    assert f"Assembled for {at(TICKS[1])}." in second["research"][f"market-{two}.md"]


def test_research_items_without_a_dated_allowed_source_or_with_hindsight_are_dropped(
    world: World,
) -> None:
    review = Settings(review="Market feed=drop-first")
    research = "Market feed=pair;AAPL ticker feed=mixed;MSFT ticker feed=mostly-dropped"
    harness = world(Setup(research=research, settings=review))
    result = harness.at(LATER).run(*through(1))
    assert result.code == 0, result.err

    [package] = packages(result)
    shown = harness.sp("package", "show", package).out
    assert (
        f"    ticker_feed MSFT at {at(TICKS[0])}: rejected:"
        " it lost 4 of the 5 items it wrote, more than half"
    ) in shown
    assert harness.claude.researched().count(("MSFT ticker feed", "mostly-dropped")) == 2

    [record] = research_sets(harness)
    drops = {(d["subject"], d["text"].split(" [")[0], d["reason"]) for d in record["drops"]}
    reasons = {(subject, text): reason for subject, text, reason in drops}
    assert {subject for subject, _ in reasons} == {"AAPL", "market"}
    assert (
        reasons[("market", "- fake: a fact")] == "the reviewer flagged it: fake: hindsight wording"
    )
    for dropped in ("no source", "undated", "later", "a blog"):
        assert ("AAPL", f"- fake: {dropped}") in reasons

    [call] = harness.claude.calls()
    served = call["research"]
    assert f"MSFT-feed-{stamp(TICKS[0])}.md" not in served
    aapl = served[f"AAPL-feed-{stamp(TICKS[0])}.md"]
    assert "fake: a fact 4" in aapl
    assert not any(f"fake: {text}" in aapl for text in ("no source", "undated", "later", "a blog"))
    market = served[f"market-{stamp(TICKS[0])}.md"]
    assert "fake: a fact 2" in market


def test_a_symbol_is_served_once_its_company_file_meets_the_bar_and_rewritten_after_earnings(
    world: World,
) -> None:
    reported = datetime(2026, 12, 1, 21, tzinfo=UTC)  # after the first tick, before the second
    earnings = FakeEarnings({AAPL: [reported]})
    market = FakeMarket(FakeSource(HISTORIES), FakeOpens(OPENS), earnings)
    # KO's first file cites sources too old for the bar; the next tick rewrites it.
    harness = world(Setup(research="KO company file=stale,product", market=market))
    result = harness.at(LATER).run(*through(2))
    assert result.code == 0, result.err
    assert harness.claude.researched().count(("KO company file", "stale")) == 1

    first, second = packages(result)
    assert "  withheld: KO" in harness.sp("package", "show", first).out
    assert "  withheld: none" in harness.sp("package", "show", second).out
    before, after = harness.claude.calls()
    assert "KO" not in before["prices"]
    assert not any(name.startswith("KO") for name in before["research"])
    assert "KO" in after["prices"]
    ko = after["research"]["KO.md"]
    assert all(section in ko for section in SECTIONS)
    assert f"Assembled for {at(TICKS[1])}." in ko

    # AAPL reported after its file was written, so its file is rewritten; MSFT's is not.
    researched = harness.claude.researched()
    assert researched.count(("AAPL company file", "product")) == 2
    assert researched.count(("MSFT company file", "product")) == 1
    assert f"Assembled for {at(TICKS[1])}." in after["research"]["AAPL.md"]
    assert f"Assembled for {at(TICKS[0])}." in after["research"]["MSFT.md"]


def test_the_report_lists_each_research_sessions_counts_and_the_samples_disagreements(
    world: World,
) -> None:
    harness = world(Setup(settings=Settings(review="AAPL ticker feed=disagree")))
    settings = harness.universe / "universe.toml"
    text = settings.read_text(encoding="utf-8")
    sampled = text.replace("[research.reviewer]\n", "[research.reviewer]\nsample_one_in = 1\n")
    settings.write_text(sampled, encoding="utf-8")
    result = harness.at(LATER).run(*through(1))
    assert result.code == 0, result.err

    report = harness.sp("report").out
    sessions = report.index("research sessions")
    listed = [line.split() for line in report[sessions + 2 : report.index("", sessions)]]
    # The market feed's, each ticker feed's and each company file's two sessions.
    rows = [row for row in listed if row[0] != "total"]
    assert len(rows) == 2 * (1 + 2 * len(MEMBERS))
    stamp = at(TICKS[0])
    aapl = [row for row in rows if row[:3] == [stamp, "ticker_feed", "AAPL"]]
    assert [row[3:-1] for row in aapl] == [["research", "1", "2", "1"], ["review", "1", "0", "1"]]
    for session_row in aapl:
        transcript = read_transcript(DataDir(harness.data), session_row[-1])
        assert (transcript["subject"], transcript["purpose"]) == ("AAPL", session_row[3])
    assert ["total", "ticker_feed", "research", "6", "3"] in listed

    found = report.index("sample disagreements")
    header, row, note = report[found + 1 : found + 4]
    assert header.split()[:3] == ["as", "of", "product"]
    assert row.split()[:5] == [stamp, "ticker_feed", "AAPL", "record", "keep"]
    assert "https://example.com/fact" in row
    assert row.endswith("fake: the page shows another date")
    # Every item with evidence was sampled; only the AAPL feed's page disagreed.
    assert note.strip().startswith("sampled items: ")
    assert note.strip().endswith("; disagreements: 1")
