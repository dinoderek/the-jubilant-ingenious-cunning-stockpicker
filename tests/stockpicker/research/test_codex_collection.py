"""Codex-backed research and review through the production collection path."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.filed import read_transcript
from stockpicker.research import web
from stockpicker.research.collect import collect_products
from stockpicker.research.outputs import FAILED, REJECTED, SAVED, current_company_file
from stockpicker.research.products import COMPANY_PRODUCT, MARKET_FEED, TICKER_PRODUCT
from tests.stockpicker.pickers.fake_codex_install import requests
from tests.stockpicker.research.codex_research import (
    MISSING,
    URL,
    Script,
    codex_agent,
    fetch,
    product,
    review,
    setup,
)
from tests.stockpicker.research.test_collect import AAPL, CUTOFF, NEXT, fake, tick

CONFIRMED = {"source": "confirmed", "verdict": "keep"}
FETCHED = {**CONFIRMED, "checked": "fetch"}
SAMPLED = {**FETCHED, "agreement": "disagrees", "difference": "The page corrected its publisher."}


def test_codex_reviews_claude_and_files_all_research_products(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = fake(tmp_path, monkeypatch)
    at = tick(concurrency=1, one_in=1)
    at = replace(at, universe=replace(at.universe, symbols=(AAPL,)))
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: Market feed": [[fetch(), product(CUTOFF)]],
            "research: AAPL company file": [[fetch(), product(CUTOFF, COMPANY_PRODUCT, AAPL)]],
            "review: Market feed": [[fetch(), review([SAMPLED] * 5)]],
            "review: AAPL ticker feed": [
                [
                    ("WebSearch", {"query": "unavailable to reviewer"}),
                    fetch(),
                    review([SAMPLED]),
                ]
            ],
            "review: AAPL company file": [[fetch(), review([SAMPLED] * 6)]],
        },
    )
    agents = {
        key: agent if key == TICKER_PRODUCT.name else codex_agent(agent)
        for key, agent in at.settings.agents.items()
    }
    data = DataDir(data_dir)
    out = collect_products(data, replace(at, settings=replace(at.settings, agents=agents)))
    assert claude.researched() == [("AAPL ticker feed", "product")]
    assert claude.reviewed() == []
    assert out.market is not None
    for output in (out.market, out.tickers[AAPL], out.company_files[AAPL]):
        assert output.record["outcome"] == SAVED
        assert output.record["evidence"][0]["url"] == URL
        assert output.record["disagreements"]
        for session in output.record["sessions"]:
            assert session["fetches"] == 1
        verifier = output.record["sessions"][-1]
        assert (verifier["provider"], verifier["requested_effort"]) == ("codex", "low")
        assert verifier["searches"] == 0
    threads = [r["params"] for r in requests(tmp_path) if r.get("method") == "thread/start"]
    assert {frozenset(t["name"] for t in p["dynamicTools"]) for p in threads} == {
        frozenset(),
        frozenset({"WebFetch", "WebSearch", "Write"}),
        frozenset({"WebFetch", "Read", "Write"}),
    }


def test_interleaved_fetches_and_failed_fetches_are_counted_once(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = tick(concurrency=1)
    agents = {**at.settings.agents, MARKET_FEED: codex_agent(at.settings.agents[MARKET_FEED])}
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: Market feed": [
                [
                    ("WebSearch", {"query": "dated news"}),
                    fetch(MISSING),
                    fetch(),
                    ("WebFetch", {"url": URL}),
                    product(CUTOFF),
                ]
            ],
        },
    )
    data = DataDir(data_dir)
    market = collect_products(
        data, replace(at, settings=replace(at.settings, agents=agents))
    ).market
    assert market is not None
    record = market.record
    assert [row["url"] for row in record["evidence"]] == [URL]
    assert "Verified fixture" in record["evidence"][0]["text"]
    assert (record["sessions"][0]["searches"], record["sessions"][0]["fetches"]) == (1, 2)
    assert record["sessions"][1]["fetches"] == 0
    transcript = read_transcript(data, record["sessions"][0]["transcript"])
    assert "purporting to show a source" in str(transcript["events"])


def test_incomplete_research_evidence_is_retained_and_the_reviewer_fetches(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = tick(concurrency=1)
    at = replace(at, universe=replace(at.universe, symbols=()))
    agents = {role: codex_agent(agent) for role, agent in at.settings.agents.items()}
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: Market feed": [[fetch(), product(CUTOFF)]],
            "review: Market feed": [[fetch(), review([FETCHED] * 5)]],
        },
    )
    pages = iter(("Undated result", "Published 2026-11-30 by Example News. The fact."))
    monkeypatch.setattr(web, "_get", lambda url, _: (url, "text/plain", next(pages)))
    market = collect_products(
        DataDir(data_dir), replace(at, settings=replace(at.settings, agents=agents))
    ).market
    assert market is not None
    assert market.record["outcome"] == SAVED
    assert "Undated result" in market.record["evidence"][0]["text"]
    assert market.record["sessions"][-1]["fetches"] == 1
    assert all(row["checked"] == "fetch" for row in market.record["verdicts"])


def test_quota_during_a_codex_cutoff_claim_does_not_file_a_refusal(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = tick(concurrency=1)
    at = replace(at, universe=replace(at.universe, symbols=()))
    agents = {**at.settings.agents, MARKET_FEED: codex_agent(at.settings.agents[MARKET_FEED])}
    at = replace(at, settings=replace(at.settings, agents=agents))
    setup(tmp_path, monkeypatch, {"research: Market feed": [[fetch(), product(CUTOFF)]]})
    answer = tmp_path / "claim-answer"
    answer.write_text("usage-limit", encoding="utf-8")
    data = DataDir(data_dir)
    stopped = collect_products(data, at)
    assert stopped.halted
    assert stopped.market is None
    assert not (tmp_path / "research-Market feed").exists()

    answer.write_text("2026-05", encoding="utf-8")
    resumed = collect_products(data, at)
    assert not resumed.halted
    assert resumed.market is not None
    assert resumed.market.record["outcome"] == SAVED


@pytest.mark.parametrize("failure", ["crash", "turn-limit"])
def test_failed_codex_attempts_are_filed_without_output(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    at = tick(concurrency=1)
    agents = {**at.settings.agents, MARKET_FEED: codex_agent(at.settings.agents[MARKET_FEED])}
    budgets = {
        **at.settings.budgets,
        MARKET_FEED: replace(at.settings.budgets[MARKET_FEED], turns=1),
    }
    script: Script = "crash" if failure == "crash" else [fetch(), product(CUTOFF)]
    setup(tmp_path, monkeypatch, {"research: Market feed": [script]})
    data = DataDir(data_dir)
    market = collect_products(
        data, replace(at, settings=replace(at.settings, agents=agents, budgets=budgets))
    ).market
    assert market is not None
    assert market.record["outcome"] == FAILED
    assert len(market.record["sessions"]) == 2
    assert all(
        row["outcome"] == failure and row["fetches"] == 0 for row in market.record["sessions"]
    )


def test_research_and_review_reuse_their_prefix_across_fresh_tick_sessions(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = tick(concurrency=1, one_in=1)
    agents = {role: codex_agent(agent) for role, agent in at.settings.agents.items()}
    at = replace(
        at, universe=replace(at.universe, symbols=()), settings=replace(at.settings, agents=agents)
    )
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: Market feed": [
                "partial-usage-crash",
                [fetch(), product(CUTOFF)],
                [fetch(), product(NEXT)],
            ],
            "review: Market feed": [[fetch(), review([SAMPLED] * 5)]],
        },
    )
    data = DataDir(data_dir)
    market = collect_products(data, at).market
    assert market is not None
    assert market.record["outcome"] == SAVED
    failed, researched, reviewed = market.record["sessions"]
    assert (failed["outcome"], failed["tokens"]) == (
        "crash",
        {"input": 85, "output": 0, "cache_creation": 5, "cache_read": 10},
    )
    assert (
        researched["tokens"]
        == reviewed["tokens"]
        == {"input": 510, "output": 12, "cache_creation": None, "cache_read": 690}
    )
    for number, summary in enumerate((failed, researched, reviewed)):
        transcript = read_transcript(data, summary["transcript"])
        assert transcript["tokens"] == summary["tokens"]
        assert transcript["purpose"] == ("research" if number < 2 else "review")
        assert transcript["events"]
    before_repeat = requests(tmp_path)
    assert collect_products(data, at).market == market
    assert requests(tmp_path) == before_repeat

    later = replace(at, universe=replace(at.universe, instant=NEXT), since=CUTOFF)
    later_market = collect_products(data, later).market
    assert later_market is not None
    assert later_market.record["outcome"] == SAVED
    initial_threads, initial_prompts = work_requests(before_repeat)
    later_threads, later_prompts = work_requests(requests(tmp_path)[len(before_repeat) :])
    for initial, following in zip(initial_threads[-2:], later_threads, strict=True):
        assert initial["cwd"] != following["cwd"]
        assert initial["ephemeral"]
        assert following["ephemeral"]
        assert initial["baseInstructions"] == following["baseInstructions"]
        assert initial["dynamicTools"] == following["dynamicTools"]
    for original, updated in zip(initial_prompts[-2:], later_prompts, strict=True):
        prefix = original.split(" The cutoff is", 1)[0]
        assert len(prefix) > 1000
        assert updated.startswith(prefix)
        assert format_instant(CUTOFF) not in prefix
        assert format_instant(NEXT) in updated[len(prefix) :]
        assert original != updated


def work_requests(sent: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    threads = [
        r["params"]
        for r in sent
        if r.get("method") == "thread/start" and r["params"]["dynamicTools"]
    ]
    prompts = [r["params"]["input"][0]["text"] for r in sent if r.get("method") == "turn/start"]
    return threads, [p for p in prompts if not p.startswith("What is your knowledge cutoff:")]


def test_unverifiable_codex_rewrite_drops_items_and_preserves_current_file(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake(tmp_path, monkeypatch, research="AAPL ticker feed=product,flagged")
    data = DataDir(data_dir)
    first = tick(concurrency=1)
    first = replace(first, universe=replace(first.universe, symbols=(AAPL,)))
    initial = collect_products(data, first).company_files[AAPL]
    later = tick(NEXT, concurrency=1, one_in=1)
    later = replace(later, universe=replace(later.universe, symbols=(AAPL,)))
    agents = {
        key: agent if key == TICKER_PRODUCT.name else codex_agent(agent)
        for key, agent in later.settings.agents.items()
    }
    cited = "https://example.com/rewrite"
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: Market feed": [[fetch(), product(NEXT)]],
            "research: AAPL company file": [[product(NEXT, COMPANY_PRODUCT, AAPL, cited=cited)]],
            "review: Market feed": [[fetch(), review([SAMPLED] * 5)]],
            "review: AAPL ticker feed": [[fetch(), review([SAMPLED])]],
            # The model claims verification, but its attempted fetch failed and points elsewhere.
            "review: AAPL company file": [[fetch(MISSING), review([FETCHED] * 6)]],
        },
    )
    rewritten = (
        collect_products(data, replace(later, settings=replace(later.settings, agents=agents)))
        .company_files[AAPL]
        .record
    )
    assert rewritten["outcome"] == REJECTED
    assert rewritten["trigger"] == "the ticker feed flags it: fake: results are out."
    assert len(rewritten["rounds"]) == 2
    assert all(v["source"] == "unconfirmed" for v in rewritten["verdicts"])
    work = [
        r["params"]["input"][0]["text"]
        for r in requests(tmp_path)
        if r.get("method") == "turn/start"
    ]
    assert any(
        "fake: results are out." in text and "Template:\n\n# AAPL company file" in text
        for text in work
    )
    assert current_company_file(data, "small", AAPL, NEXT) == initial
