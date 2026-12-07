"""One tick's research products, with the fake `claude` writing each product."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import Agent
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol
from stockpicker.data.earnings import refresh_earnings
from stockpicker.ledger.filed import read_transcript
from stockpicker.pickers.session import Outcome, SessionResult, Tokens
from stockpicker.research.bar import NO_FILE
from stockpicker.research.collect import (
    Products,
    ResearchTick,
    _file,
    _job,
    _Round,
    _Run,
    collect_products,
)
from stockpicker.research.outputs import (
    FAILED,
    REFUSED,
    REJECTED,
    SAVED,
    current_company_file,
    find_output,
)
from stockpicker.research.products import (
    COMPANY_SECTIONS,
    MARKET_SECTIONS,
    NO_FIGURES,
    TICKER_PRODUCT,
)
from stockpicker.research.researcher import TURN_LIMITED, Attempt
from stockpicker.universe.builder import ResolvedUniverse
from stockpicker.universe.definition import Budget, load_universe
from tests.stockpicker.data.fakes import FakeEarnings
from tests.stockpicker.pickers.fake_claude import FETCHES, SEARCHES
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, Settings, install

REPO = Path(__file__).resolve().parents[3]
CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
NEXT = CUTOFF + timedelta(days=1)
AAPL, MSFT = Symbol("AAPL"), Symbol("MSFT")
FEEDS = ["Market feed", "AAPL ticker feed", "MSFT ticker feed"]
FILES = ["AAPL company file", "MSFT company file"]


def tick(at: datetime = CUTOFF, concurrency: int = 4) -> ResearchTick:
    settings = load_universe(REPO / "universes" / "starter").research
    universe = ResolvedUniverse("universes/x:1", "small", at, "small-00000000", (AAPL, MSFT))
    return ResearchTick(
        universe, replace(settings, concurrency=concurrency), at - timedelta(days=1)
    )


def fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    research: str = "",
    model: str = "",
    review: str = "",
) -> FakeClaude:
    settings = Settings(model=model, review=review)
    return install(tmp_path, monkeypatch, "ok", research=research, settings=settings)


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def subjects(claude: FakeClaude) -> list[str]:
    return sorted(call["subject"] for call in claude.research_calls())


def test_one_ticks_products_are_saved_and_a_repeat_runs_no_session_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    products = collect_products(data, tick())
    assert subjects(claude) == sorted(FEEDS + FILES)
    assert products.market is not None
    outputs = [products.market, *products.tickers.values(), *products.company_files.values()]
    assert [o.record["outcome"] for o in outputs] == [SAVED] * 5
    assert all(o.record["drops"] == [] for o in outputs)
    assert all(o.record["universe_id"] == "small-00000000" for o in outputs)
    market = products.market.record
    assert [s["heading"] for s in market["sections"]] == list(MARKET_SECTIONS)
    assert all(len(s["items"]) == 1 for s in market["sections"])
    assert products.tickers[AAPL].flag() is not None
    assert products.tickers[AAPL].record["flag"] == {"update": False, "reason": None}
    aapl = products.company_files[AAPL].record
    assert (aapl["trigger"], aapl["bar"]) == (NO_FILE, [])
    assert aapl["since"] == format_instant(CUTOFF - timedelta(days=1))
    assert [s["heading"] for s in aapl["sections"]] == list(COMPANY_SECTIONS)
    assert current_company_file(data, "small", "AAPL", CUTOFF) == products.company_files[AAPL]
    assert products.market.render().startswith(
        f"# Market feed\n\nAssembled for {format_instant(CUTOFF)}.\n\n## Indices\n\n- fake: a fact"
    )
    assert aapl["rounds"] == [{"items": 6, "dropped": 0, "reviewed": 6}]
    researched, reviewed = aapl["sessions"]
    assert [(s["purpose"], s["round"]) for s in (researched, reviewed)] == [
        ("research", 1),
        ("review", 1),
    ]
    assert (researched["model"], researched["outcome"]) == ("claude-sonnet-5-5", "ok")
    transcript = read_transcript(data, researched["transcript"])
    assert (transcript["product"], transcript["subject"]) == ("company_file", "AAPL")
    assert read_transcript(data, reviewed["transcript"])["purpose"] == "review"
    assert aapl["settings"]["reviewer"] == {"model": "sonnet", "effort": "medium"}
    budget = {"max_searches": 12, "max_fetches": 18, "max_turns": 50}
    assert {k: aapl["settings"][k] for k in budget} == budget
    assert (researched["searches"], researched["fetches"]) == (SEARCHES, FETCHES)
    assert (reviewed["searches"], reviewed["fetches"]) == (0, 6)
    turns = {"Market feed": "40", "AAPL ticker feed": "25", "AAPL company file": "50"}
    for call in claude.research_calls():
        task = " ".join(call["argv"][call["argv"].index("--print") + 1].split())
        assert format_instant(CUTOFF) in task
        assert NO_FIGURES in task
        assert "Ask every web fetch for the page's publication date" in task
        if call["subject"] in turns:
            assert call["argv"][call["argv"].index("--max-turns") + 1] == turns[call["subject"]]
        if call["subject"] == "AAPL company file":
            assert "Your budget is 12 web searches and 18 web fetches" in task
        assert call["argv"][call["argv"].index("--tools") + 1] == "WebSearch,WebFetch,Write"

    assert sorted(call["subject"] for call in claude.review_calls()) == sorted(FEEDS + FILES)
    for call in claude.review_calls():
        task = call["argv"][call["argv"].index("--print") + 1]
        assert format_instant(CUTOFF) in task
        assert "--max-turns" not in call["argv"]
        assert call["argv"][call["argv"].index("--tools") + 1] == "WebFetch,Read,Write"

    before, calls = sizes(data), len(claude.research_calls()) + len(claude.review_calls())
    assert collect_products(data, tick()) == products
    assert len(claude.research_calls()) + len(claude.review_calls()) == calls
    assert sizes(data) == before


def test_the_mechanical_check_records_each_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=mixed")
    products = collect_products(DataDir(data_dir), tick())
    feed = products.tickers[AAPL].record
    assert [item["text"] for item in feed["sections"][0]["items"]] == [
        f"- fake: a fact{n} [source: news 2026-11-30 https://example.com/fact{k}]"
        for n, k in [("", ""), (" 2", "2"), (" 3", "3"), (" 4", "4")]
    ]
    # Half its items lost is not more than half: the output is kept, and only the four
    # items that passed went to the reviewer.
    assert feed["outcome"] == SAVED
    assert feed["rounds"] == [{"items": 8, "dropped": 4, "reviewed": 4}]
    (review,) = (c for c in claude.review_calls() if c["subject"] == "AAPL ticker feed")
    assert review["items"] == 4
    reasons = [(d["section"], d["reason"]) for d in feed["drops"]]
    assert reasons == [
        ("News", "no source"),
        ("News", "the source is undated"),
        ("News", "the source is dated 2026-12-02, after the cutoff 2026-12-01T13:30:00Z"),
        ("News", "the source kind 'blog' is not allowed"),
    ]
    assert products.tickers[MSFT].record["drops"] == []


def test_a_company_file_is_rewritten_when_flagged_or_below_the_bar_and_kept_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=product,flagged,product")
    data = DataDir(data_dir)
    first = collect_products(data, tick())
    later = collect_products(data, tick(NEXT))
    assert sorted(later.company_files) == [AAPL]
    aapl = later.company_files[AAPL].record
    assert aapl["trigger"] == "the ticker feed flags it: fake: results are out."
    assert current_company_file(data, "small", "MSFT", NEXT) == first.company_files[MSFT]
    assert subjects(claude).count("MSFT company file") == 1

    # The earnings report after MSFT's file puts it below the bar at the next tick.
    third = NEXT + timedelta(days=1)
    refresh_earnings(data, FakeEarnings({MSFT: [NEXT + timedelta(hours=7)]}), [MSFT], third)
    rewritten = collect_products(data, tick(third)).company_files
    assert sorted(rewritten) == [MSFT]
    assert (
        rewritten[MSFT]
        .record["trigger"]
        .startswith(
            "it is below the minimum bar: it was assembled for 2026-12-01T13:30:00Z, before the"
            " latest earnings date"
        )
    )


def test_a_file_is_kept_whatever_its_age(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    first = collect_products(data, tick()).company_files
    much_later = CUTOFF + timedelta(days=500)
    assert collect_products(data, tick(much_later)).company_files == {}
    assert subjects(claude).count("AAPL company file") == 1
    assert current_company_file(data, "small", "AAPL", much_later) == first[AAPL]


def test_a_file_written_below_the_bar_records_why_and_is_rewritten_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(tmp_path, monkeypatch, research="AAPL company file=stale,product")
    data = DataDir(data_dir)
    stale = collect_products(data, tick()).company_files[AAPL].record
    assert stale["outcome"] == SAVED
    assert "'Business profile': its newest source" in stale["bar"][0]
    fresh = collect_products(data, tick(NEXT)).company_files
    assert sorted(fresh) == [AAPL]
    assert fresh[AAPL].record["trigger"].startswith("it is below the minimum bar: ")
    assert fresh[AAPL].record["bar"] == []


def test_a_failed_or_refused_product_is_recorded_and_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="AAPL ticker feed=bad;Market feed=crash")
    data = DataDir(data_dir)
    products = collect_products(data, tick())
    feed = products.tickers[AAPL].record
    assert (feed["outcome"], feed["text"], feed["flag"]) == (FAILED, None, None)
    assert feed["error"] == (
        "ticker-feed.md lacks the heading '## News', in order; ticker-feed.md lacks the"
        " heading '## Company file update', in order"
    )
    assert len(feed["sessions"]) == 2
    assert products.market is not None
    assert products.market.record["error"] == "the last session ended: crash"
    # A failed feed has no flag: the file is still written, for it has none.
    assert products.company_files[AAPL].record["trigger"] == NO_FILE
    calls = len(claude.research_calls())
    collect_products(data, tick())
    assert len(claude.research_calls()) == calls


def test_a_session_the_turn_limit_stopped_is_retried_and_recorded_with_its_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(
        tmp_path,
        monkeypatch,
        research="AAPL ticker feed=turn-limit,product;MSFT ticker feed=turn-limit",
    )
    products = collect_products(DataDir(data_dir), tick())
    aapl = products.tickers[AAPL].record
    assert aapl["outcome"] == SAVED
    stopped, done = (s for s in aapl["sessions"] if s["purpose"] == "research")
    assert (stopped["outcome"], stopped["problems"]) == ("turn-limit", [TURN_LIMITED])
    assert (stopped["searches"], stopped["fetches"]) == (1, 0)
    assert (done["outcome"], done["searches"], done["fetches"]) == ("ok", SEARCHES, FETCHES)
    msft = products.tickers[MSFT].record
    assert (msft["outcome"], msft["error"]) == (FAILED, TURN_LIMITED)


def test_a_refused_session_is_recorded_as_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    fake(tmp_path, monkeypatch, model="claude-unknown-1")
    products = collect_products(DataDir(data_dir), tick())
    assert products.market is not None
    market = products.market.record
    assert market["outcome"] == REFUSED
    assert market["error"].startswith("refused by the cutoff guard: ")
    assert products.company_files[AAPL].record["outcome"] == REFUSED


def test_the_usage_limit_files_nothing_so_a_later_collection_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch, research="Market feed=usage-limit,product")
    data = DataDir(data_dir)
    halted = collect_products(data, tick(concurrency=1))
    assert halted == Products(None, {}, {})
    assert subjects(claude) == ["Market feed"]
    resumed = collect_products(data, tick(concurrency=1))
    assert resumed.market is not None
    assert resumed.market.record["outcome"] == SAVED
    assert sorted(resumed.company_files) == [AAPL, MSFT]


def test_a_retry_the_usage_limit_cut_short_files_nothing_but_spent_retries_file_failed(
    data_dir: Path,
) -> None:
    data, at = DataDir(data_dir), tick()
    crashed = Attempt(["claude"], SessionResult(Outcome.CRASH, 3, 0, Tokens()), None, ())
    job = _job(at, TICKER_PRODUCT, AAPL)
    halted = _Run(data, at, lambda _: None, lambda: 0.0)
    halted.halted.set()
    # Another job hit the usage limit before this one's retry (`retries = 1`) started.
    assert _file(halted, job, [_Round([crashed])]) is None
    assert find_output(data, job.key) is None
    spent = _file(halted, job, [_Round([crashed, crashed])])
    assert spent is not None
    assert spent.record["outcome"] == FAILED
    other = _job(at, TICKER_PRODUCT, MSFT)
    unhalted = _file(_Run(data, at, lambda _: None, lambda: 0.0), other, [_Round([crashed])])
    assert unhalted is not None
    assert unhalted.record["outcome"] == FAILED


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
    assert feed["rounds"] == [{"items": 2, "dropped": 1, "reviewed": 2}]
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
        {"items": 1, "dropped": 1, "reviewed": 1},
        {"items": 1, "dropped": 0, "reviewed": 1},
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
    assert collect_products(data, tick(concurrency=1)) == Products(None, {}, {})
    assert claude.reviewed() == [("Market feed", "usage-limit")]
    assert subjects(claude) == ["Market feed"]
    resumed = collect_products(data, tick(concurrency=1))
    assert resumed.market is not None
    assert resumed.market.saved
    assert sorted(resumed.company_files) == [AAPL, MSFT]


def test_another_reviewer_or_prompt_makes_another_output_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    at = tick()
    collect_products(data, at)
    calls = len(claude.review_calls())
    assert calls == 5
    agents = {**at.settings.agents, "reviewer": Agent("haiku", "low", timedelta(1), 0)}
    changed = replace(at, settings=replace(at.settings, agents=agents))
    again = collect_products(data, changed)
    # The three feeds run again; the files, kept whatever the settings, do not.
    assert len(claude.review_calls()) == calls + 3
    assert again.market is not None
    assert again.market.record["settings"]["reviewer"] == {"model": "haiku", "effort": "low"}


def test_another_budget_makes_another_output_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    claude = fake(tmp_path, monkeypatch)
    data = DataDir(data_dir)
    at = tick()
    collect_products(data, at)
    calls = len(claude.research_calls())
    budgets = {**at.settings.budgets, "market_feed": Budget(1, 1, 5)}
    again = collect_products(data, replace(at, settings=replace(at.settings, budgets=budgets)))
    assert len(claude.research_calls()) == calls + 1
    assert again.market is not None
    assert again.market.record["settings"]["max_turns"] == 5
    # A soft budget: a session over it still files its output, and its counts show it.
    assert again.market.saved
    assert again.market.record["sessions"][0]["searches"] == SEARCHES > 1
