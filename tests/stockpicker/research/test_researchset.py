"""Research sets: this tick's feeds, the lookback's earlier feeds, and the current files."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.config import Agent
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Symbol
from stockpicker.ledger.filed import RESEARCH_SETS, FiledRecord
from stockpicker.research.collect import ResearchTick, collect_products
from stockpicker.research.outputs import (
    FAILED,
    REFUSED,
    REJECTED,
    SAVED,
    Output,
    OutputKey,
    file_output,
    read_output,
)
from stockpicker.research.products import (
    COMPANY_FILE,
    MARKET,
    MARKET_FEED,
    TICKER_FEED,
)
from stockpicker.research.researchset import (
    MISSING,
    NOT_FILED,
    Dropped,
    Gap,
    ResearchSetError,
    _research_set,
    build_research_set,
    find_research_set,
)
from stockpicker.universe.builder import ResolvedUniverse
from stockpicker.universe.definition import ResearchSettings, load_universe
from tests.stockpicker.pickers.fake_claude_install import Settings, install

REPO = Path(__file__).resolve().parents[3]
CUTOFF = datetime(2026, 12, 8, 13, 30, tzinfo=UTC)
DAY = timedelta(days=1)
AAPL, MSFT = Symbol("AAPL"), Symbol("MSFT")
SETTINGS = load_universe(REPO / "universes" / "starter").research
KEY = {"prompt_version": 1, "model": "sonnet", "effort": "high", "sources": ["news"]}
HEADINGS = {MARKET_FEED: "Indices", TICKER_FEED: "News", COMPANY_FILE: "Business profile"}


def universe(at: datetime = CUTOFF, symbols: tuple[Symbol, ...] = (AAPL, MSFT)) -> ResolvedUniverse:
    return ResolvedUniverse("universes/x:1", "small", at, "small-00000000", symbols)


@dataclass(frozen=True)
class Store:
    """Files research outputs by hand into a data directory; with `below`, each company
    file is below the bar for those reasons, else it meets it."""

    data: DataDir
    below: tuple[str, ...] = ()

    def put(
        self,
        at: datetime,
        product: str,
        subject: str,
        drops: int = 0,
        fail: tuple[str, str] | None = None,
    ) -> Output:
        """Files an output: one item and `drops` dropped ones, or, with `fail`, an output
        with that outcome and error and no items."""
        key = OutputKey("small", at, at - DAY, product, subject, KEY)
        source = {
            "kind": "news",
            "published": "2026-11-30",
            "url": f"https://example.com/{subject}",
        }
        text = f"- {product} {subject} {at:%m-%d} [source: news 2026-11-30 x]"
        items = [] if fail else [{"text": text, "source": source}]
        sections = [] if fail else [{"heading": HEADINGS[product], "items": items}]
        lost = [
            {"section": HEADINGS[product], "text": f"- lost {n}", "reason": "no source"}
            for n in range(drops)
        ]
        outcome, error = fail or (SAVED, None)
        record = {
            "universe_id": "small-00000000",
            "outcome": outcome,
            "error": error,
            "text": "written",
            "sections": sections,
            "drops": lost,
            "flag": None,
            "trigger": None,
            "bar": list(self.below) if product == COMPANY_FILE else None,
            "rounds": [],
            "sessions": [],
        }
        return file_output(self.data, key, record)


def tick_of(data: DataDir, at: datetime, symbols: tuple[Symbol, ...] = (AAPL, MSFT)) -> None:
    """Files a saved market feed and a saved ticker feed per symbol at `at`."""
    Store(data).put(at, MARKET_FEED, MARKET)
    for symbol in symbols:
        Store(data).put(at, TICKER_FEED, symbol)


def earlier(count: int) -> list[datetime]:
    return [CUTOFF - DAY * n for n in range(1, count + 1)]


def test_a_set_holds_this_ticks_feeds_exactly_the_lookbacks_earlier_ones_and_each_current_file(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    assert SETTINGS.feed_lookback == 5
    for at in [CUTOFF, *earlier(7)]:
        tick_of(data, at, (AAPL, MSFT, Symbol("GONE")))
    files = {s: Store(data).put(CUTOFF - 10 * DAY, COMPANY_FILE, s) for s in (AAPL, MSFT)}
    built = build_research_set(data, universe(), SETTINGS, earlier(7))
    assert built.ticks == (CUTOFF, *earlier(5))
    assert [f.instant for f in built.feeds] == [CUTOFF, *earlier(5)]
    for feeds in built.feeds:
        assert feeds.market is not None
        assert read_output(data, feeds.market).record["instant"].startswith(f"{feeds.instant:%F}")
        assert sorted(feeds.tickers) == [AAPL, MSFT]
        assert read_output(data, feeds.tickers[AAPL]).instant == feeds.instant
    assert built.company_files == {s: o.pointer for s, o in files.items()}
    assert (built.withheld, built.gaps, built.drops) == ((), (), ())
    assert (built.universe, built.universe_id, built.instant) == ("small", "small-00000000", CUTOFF)
    assert built.pointer.startswith(f"{RESEARCH_SETS}/")
    assert find_research_set(data, "small", CUTOFF, SETTINGS.digest()) == built


def test_with_no_earlier_ticks_the_set_holds_this_ticks_alone(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    tick_of(data, CUTOFF)
    for symbol in (AAPL, MSFT):
        Store(data).put(CUTOFF, COMPANY_FILE, symbol)
    built = build_research_set(data, universe(), SETTINGS, [])
    assert built.ticks == (CUTOFF,)
    assert len(built.feeds) == 1
    assert sorted(built.company_files) == [AAPL, MSFT]


def test_a_symbol_with_no_company_file_at_all_is_withheld_with_all_its_research(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    tick_of(data, CUTOFF)
    Store(data).put(CUTOFF - 3 * DAY, COMPANY_FILE, AAPL)
    # A file from after the instant, a failed one and another universe's are no file.
    Store(data).put(CUTOFF + DAY, COMPANY_FILE, MSFT)
    failed = Store(data).put(CUTOFF, COMPANY_FILE, MSFT, fail=(FAILED, "boom"))
    built = build_research_set(data, universe(), SETTINGS, [])
    assert built.withheld == (MSFT,)
    assert sorted(built.company_files) == [AAPL]
    assert sorted(built.feeds[0].tickers) == [AAPL]
    assert [g for g in built.gaps if g.product == TICKER_FEED] == []
    assert built.gaps == (Gap(CUTOFF, COMPANY_FILE, "MSFT", FAILED, "boom", failed.pointer),)


def test_a_symbol_is_withheld_until_one_of_its_company_files_meets_the_bar(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    store, stale = Store(data), Store(data, ("'Business profile' is older than 400 days",))
    for at in (CUTOFF - 2 * DAY, CUTOFF - DAY, CUTOFF):
        tick_of(data, at)
    store.put(CUTOFF - 2 * DAY, COMPANY_FILE, AAPL)
    stale.put(CUTOFF - 2 * DAY, COMPANY_FILE, MSFT)
    first = build_research_set(data, universe(CUTOFF - 2 * DAY), SETTINGS, [])
    assert first.withheld == (MSFT,)
    assert sorted(first.company_files) == [AAPL]
    assert sorted(first.feeds[0].tickers) == [AAPL]

    # Once a version has met the bar, the newest is served, even one below it.
    met = store.put(CUTOFF - DAY, COMPANY_FILE, MSFT)
    second = build_research_set(data, universe(CUTOFF - DAY), SETTINGS, [])
    assert second.withheld == ()
    assert second.company_files[MSFT] == met.pointer
    newest = stale.put(CUTOFF, COMPANY_FILE, MSFT)
    third = build_research_set(data, universe(), SETTINGS, [])
    assert third.withheld == ()
    assert third.company_files[MSFT] == newest.pointer


def test_every_output_with_nothing_to_serve_is_a_gap_and_every_drop_of_one_served_is_kept(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    old, older = CUTOFF - DAY, CUTOFF - 2 * DAY
    rejected = Store(data).put(CUTOFF, MARKET_FEED, MARKET, fail=(REJECTED, "lost most of it"))
    Store(data).put(CUTOFF, TICKER_FEED, AAPL, drops=2)
    refused = Store(data).put(
        CUTOFF, TICKER_FEED, MSFT, fail=(REFUSED, "refused by the cutoff guard: x")
    )
    Store(data).put(old, MARKET_FEED, MARKET)
    failed = Store(data).put(old, TICKER_FEED, AAPL, fail=(FAILED, "no heading"))
    # Nothing at all was filed for MSFT at `old`, nor anything at `older`.
    Store(data).put(CUTOFF - 9 * DAY, COMPANY_FILE, AAPL, drops=1)
    Store(data).put(CUTOFF - 9 * DAY, COMPANY_FILE, MSFT)
    # This tick's rewrite of AAPL's file was rejected: the older version is served.
    file = Store(data).put(CUTOFF, COMPANY_FILE, AAPL, fail=(REJECTED, "lost half and more"))
    built = build_research_set(data, universe(), SETTINGS, [old, older])
    assert built.gaps == (
        Gap(CUTOFF, MARKET_FEED, MARKET, REJECTED, "lost most of it", rejected.pointer),
        Gap(
            CUTOFF, TICKER_FEED, "MSFT", REFUSED, "refused by the cutoff guard: x", refused.pointer
        ),
        Gap(old, TICKER_FEED, "AAPL", FAILED, "no heading", failed.pointer),
        Gap(old, TICKER_FEED, "MSFT", MISSING, NOT_FILED),
        Gap(older, MARKET_FEED, MARKET, MISSING, NOT_FILED),
        Gap(older, TICKER_FEED, "AAPL", MISSING, NOT_FILED),
        Gap(older, TICKER_FEED, "MSFT", MISSING, NOT_FILED),
        Gap(CUTOFF, COMPANY_FILE, "AAPL", REJECTED, "lost half and more", file.pointer),
    )
    assert [feeds.market is None for feeds in built.feeds] == [True, False, True]
    assert sorted(built.feeds[0].tickers) == [AAPL]
    assert built.feeds[1].tickers == {}
    assert built.drops == (
        Dropped(CUTOFF, TICKER_FEED, "AAPL", "News", "- lost 0", "no source"),
        Dropped(CUTOFF, TICKER_FEED, "AAPL", "News", "- lost 1", "no source"),
        Dropped(
            CUTOFF - 9 * DAY, COMPANY_FILE, "AAPL", "Business profile", "- lost 0", "no source"
        ),
    )
    assert sorted(built.company_files) == [AAPL, MSFT]


def test_of_several_outputs_for_one_instant_the_newest_saved_one_is_served(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    saved = Store(data).put(CUTOFF, MARKET_FEED, MARKET)
    for model, outcome in (("b", FAILED), ("c", SAVED), ("d", FAILED)):
        key = OutputKey("small", CUTOFF, CUTOFF, MARKET_FEED, MARKET, {**KEY, "model": model})
        record = {**saved.record, "outcome": outcome, "error": "x" if outcome == FAILED else None}
        filed = file_output(data, key, record)
        saved = filed if outcome == SAVED else saved
    built = build_research_set(data, universe(), SETTINGS, [])
    assert built.feeds[0].market == saved.pointer
    assert built.feeds[0].market != Store(data).put(CUTOFF, MARKET_FEED, MARKET).pointer
    assert not [g for g in built.gaps if g.product == MARKET_FEED]


def test_the_same_inputs_give_the_same_set_and_write_nothing_and_new_settings_a_new_one(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    tick_of(data, CUTOFF)
    for symbol in (AAPL, MSFT):
        Store(data).put(CUTOFF - DAY, COMPANY_FILE, symbol)
    first = build_research_set(data, universe(), SETTINGS, earlier(2))
    size = data.partition_path(RESEARCH_SETS, CUTOFF).stat().st_size
    again = build_research_set(data, universe(), SETTINGS, earlier(2))
    assert again == first
    # Saved answers win: more research, or another list of earlier ticks, changes nothing.
    Store(data).put(earlier(1)[0], MARKET_FEED, MARKET)
    assert build_research_set(data, universe(), SETTINGS, earlier(3)) == first
    assert data.partition_path(RESEARCH_SETS, CUTOFF).stat().st_size == size

    reviewer = Agent("haiku", "low", timedelta(minutes=1), 0)
    agents = {**SETTINGS.agents, "reviewer": reviewer}
    changed: ResearchSettings = replace(SETTINGS, agents=agents)
    other = build_research_set(data, universe(), changed, earlier(2))
    assert other.settings != first.settings
    assert other.id != first.id
    assert other.pointer != first.pointer
    assert other.company_files == first.company_files
    # What it serves is not what its ID is made of when the concurrency alone changes.
    assert replace(SETTINGS, concurrency=1).digest() == SETTINGS.digest()


def test_a_sets_id_is_made_of_its_content_whichever_data_directory_it_is_in(
    tmp_path: Path,
) -> None:
    def build(name: str, drops: int = 0, symbols: tuple[Symbol, ...] = (AAPL,)) -> str:
        data = DataDir(tmp_path / name)
        Store(data).put(CUTOFF, MARKET_FEED, MARKET, drops=drops)
        for symbol in symbols:
            Store(data).put(CUTOFF, COMPANY_FILE, symbol)
        return build_research_set(data, universe(symbols=symbols), SETTINGS, []).id

    first = build("a")
    assert first.startswith("small-")
    assert len(first) == len("small-") + 8
    assert build("b") == first
    # Another universe's members, or another gap, is other content.
    assert build("c", symbols=(AAPL, MSFT)) != first
    assert build("d", symbols=(MSFT,)) != first


def test_what_an_output_says_is_what_its_set_hashes(tmp_path: Path) -> None:
    ids = []
    for name, texts in (("a", "x"), ("b", "x"), ("c", "y")):
        data = DataDir(tmp_path / name)
        feed = Store(data).put(CUTOFF, MARKET_FEED, MARKET)
        key = OutputKey("small", CUTOFF, CUTOFF, COMPANY_FILE, AAPL, KEY)
        sections = [
            {
                **feed.record["sections"][0],
                "items": [{**feed.record["sections"][0]["items"][0], "text": texts}],
            }
        ]
        file_output(data, key, {**feed.record, "sections": sections})
        ids.append(build_research_set(data, universe(symbols=(AAPL,)), SETTINGS, []).id)
    assert ids[0] == ids[1] != ids[2]


@pytest.mark.parametrize(
    "times",
    [[CUTOFF], [CUTOFF + DAY], [CUTOFF - 2 * DAY, CUTOFF - DAY]],
    ids=["at", "after", "oldest-first"],
)
def test_earlier_ticks_must_be_before_the_instant_newest_first(
    tmp_path: Path, times: list[datetime]
) -> None:
    with pytest.raises(ResearchSetError, match="before the instant, newest first"):
        build_research_set(DataDir(tmp_path), universe(), SETTINGS, times)


def test_a_naive_earlier_tick_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="earlier tick"):
        build_research_set(DataDir(tmp_path), universe(), SETTINGS, [datetime(2026, 12, 7)])


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": 2},
        {"instant": "yesterday"},
        {"ticks": 3},
        {"feeds": [{"instant": "2026-12-07T13:30:00Z"}]},
        {"company_files": {"lower case": "x"}},
        {"gaps": [{"instant": "2026-12-07T13:30:00Z"}]},
        {"drops": [{}]},
        {"withheld": [1.5, None]},
    ],
)
def test_a_record_that_is_not_a_research_set_is_refused(bad: dict[str, Any]) -> None:
    good = {
        "schema": 1,
        "universe": "small",
        "universe_id": "small-00000000",
        "instant": "2026-12-08T13:30:00Z",
        "settings": "x",
        "id": "small-00000000",
        "ticks": ["2026-12-08T13:30:00Z"],
        "feeds": [],
        "company_files": {},
        "withheld": [],
        "gaps": [],
        "drops": [],
    }
    assert _research_set(FiledRecord("researchsets/x:1", good)).universe == "small"
    with pytest.raises(ResearchSetError, match="not a research set"):
        _research_set(FiledRecord("researchsets/x:1", {**good, **bad}))


def test_a_set_is_built_end_to_end_from_collected_products_with_a_rejected_output_as_a_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    install(tmp_path, monkeypatch, "ok", settings=Settings(review="Market feed=keep,drop-all"))
    data = DataDir(data_dir)
    previous = CUTOFF - DAY
    for at in (previous, CUTOFF):
        tick = ResearchTick(universe(at), SETTINGS, at - DAY)
        collect_products(data, tick)
    built = build_research_set(data, universe(), SETTINGS, [previous])
    assert built.ticks == (CUTOFF, previous)
    this, last = built.feeds
    assert this.market is None
    assert last.market is not None
    assert sorted(this.tickers) == sorted(last.tickers) == [AAPL, MSFT]
    (gap,) = built.gaps
    assert gap.output is not None
    assert gap == Gap(
        CUTOFF,
        MARKET_FEED,
        MARKET,
        REJECTED,
        "it lost 5 of the 5 items it wrote, more than half",
        gap.output,
    )
    # The rejected output keeps its drops, reachable from the gap.
    assert len(read_output(data, gap.output).record["drops"]) == 5
    # The files were written at the earlier tick and kept at this one.
    assert sorted(built.company_files) == [AAPL, MSFT]
    assert built.withheld == ()
    for pointer in built.company_files.values():
        assert read_output(data, pointer).instant == previous
    assert built.drops == ()
