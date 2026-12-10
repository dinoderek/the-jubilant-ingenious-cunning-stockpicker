"""One tick's research products, with the fake `claude` writing each product."""

import json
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
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.session import Outcome, SessionResult, Tokens
from stockpicker.research.bar import NO_FILE
from stockpicker.research.collect import (
    Products,
    ResearchTick,
    _file,
    _job,
    _Run,
    collect_products,
)
from stockpicker.research.outputs import (
    FAILED,
    REFUSED,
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
from stockpicker.research.rounds import Round
from stockpicker.universe.builder import ResolvedUniverse
from stockpicker.universe.definition import Budget, load_universe
from tests.stockpicker.data.fakes import FakeEarnings
from tests.stockpicker.pickers.fake_claude import FETCHES, PAGE, SEARCHES
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, Settings, install

REPO = Path(__file__).resolve().parents[3]
SOURCE = {"kind": "news", "published": "2026-11-30", "url": "https://example.com/fact"}
CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
NEXT = CUTOFF + timedelta(days=1)
AAPL, MSFT = Symbol("AAPL"), Symbol("MSFT")
FEEDS = ["Market feed", "AAPL ticker feed", "MSFT ticker feed"]
FILES = ["AAPL company file", "MSFT company file"]


NEVER = 2**32
"""A `sample_one_in` above every hash it divides, so no item is sampled but one whose
hash is 0, which no fixture item's is."""


def tick(at: datetime = CUTOFF, concurrency: int = 4, one_in: int = NEVER) -> ResearchTick:
    """A tick under the starter's research settings, but sampling one item in `one_in`:
    none by default, so a test says when it samples."""
    settings = load_universe(REPO / "universes" / "starter").research
    settings = replace(settings, concurrency=concurrency, sample_one_in=one_in)
    universe = ResolvedUniverse("universes/x:1", "small", at, "small-00000000", (AAPL, MSFT))
    return ResearchTick(universe, settings, at - timedelta(days=1))


def tally(
    items: int, dropped: int, on_record: int, fetched: int = 0, **given: int
) -> dict[str, int]:
    """A round's tally: the items written and dropped; those judged on their record or by a
    fetch; those given a record (`recorded`, by default those judged on it); and those
    given as verified (`verified`, by default none), each also judged; and those sampled
    (`sampled`, by default none)."""
    verified = given.get("verified", 0)
    return {
        "items": items,
        "dropped": dropped,
        "reviewed": on_record + fetched + verified,
        "recorded": given.get("recorded", on_record),
        "verified": verified,
        "on_record": on_record,
        "fetched": fetched,
        "sampled": given.get("sampled", 0),
    }


def records_given(argv: list[str]) -> list[str | None]:
    """The record each item of a reviewer prompt points to, in item order."""
    head, items = argv[argv.index("--print") + 1].split("\nItems:\n", 1)
    listed = json.loads(head.split("\nRecords:\n", 1)[1])
    records = {row["record"]: row["text"] for row in listed}
    return [records.get(item["record"]) for item in json.loads(items)]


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
    # Every source of the file was confirmed by this tick's feeds' reviews, an earlier stage.
    assert aapl["rounds"] == [tally(6, 0, on_record=0, verified=6)]
    page = PAGE.format(day="2026-11-30")
    assert aapl["evidence"] == [
        {"url": "https://example.com/fact", "prompt": "fake: the date", "text": page}
    ]
    stamp = format_instant(CUTOFF)
    confirmed = {"source": "confirmed", "checked": "verified", "verdict": "keep"}
    judged: dict[str, str | None] = {**confirmed, "agreement": None, "verified": stamp}
    assert aapl["verdicts"] == [
        {"section": heading, **SOURCE, **judged} for heading in COMPANY_SECTIONS
    ]
    researched, reviewed = aapl["sessions"]
    assert [(s["purpose"], s["round"]) for s in (researched, reviewed)] == [
        ("research", 1),
        ("review", 1),
    ]
    assert (researched["model"], researched["outcome"]) == ("claude-sonnet-5-5", "ok")
    transcript = read_transcript(data, researched["transcript"])
    assert (transcript["product"], transcript["subject"]) == ("company_file", "AAPL")
    assert read_transcript(data, reviewed["transcript"])["purpose"] == "review"
    assert aapl["disagreements"] == []
    reviewer = {"model": "sonnet", "effort": "medium", "sample_one_in": NEVER}
    assert aapl["settings"]["reviewer"] == reviewer
    budget = {"max_searches": 12, "max_fetches": 18, "max_turns": 50}
    assert {k: aapl["settings"][k] for k in budget} == budget
    assert (researched["searches"], researched["fetches"]) == (SEARCHES, FETCHES)
    # Every item was judged on the researcher's record of its page: no fetch was needed.
    assert (reviewed["searches"], reviewed["fetches"]) == (0, 0)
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
        # A company file's sources were confirmed by this tick's feeds: it gets no record.
        given = None if call["subject"] in FILES else page
        assert records_given(call["argv"]) == [given] * call["items"]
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
    assert feed["rounds"] == [tally(8, 4, on_record=4)]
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
    assert halted == Products(None, {}, {}, halted=True)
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
    halted = _Run(data, at, CutoffGuard(data, at.cutoff), lambda: 0.0)
    halted.halted.set()
    # Another job hit the usage limit before this one's retry (`retries = 1`) started.
    assert _file(halted, job, [Round([crashed])]) is None
    assert find_output(data, job.key) is None
    spent = _file(halted, job, [Round([crashed, crashed])])
    assert spent is not None
    assert spent.record["outcome"] == FAILED
    other = _job(at, TICKER_PRODUCT, MSFT)
    unhalted = _file(
        _Run(data, at, CutoffGuard(data, at.cutoff), lambda: 0.0), other, [Round([crashed])]
    )
    assert unhalted is not None
    assert unhalted.record["outcome"] == FAILED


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
    assert again.market.record["settings"]["reviewer"] == {
        "model": "haiku",
        "effort": "low",
        "sample_one_in": NEVER,
    }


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
