"""The collector over a fake market source and the fake `claude`, on the real XNYS calendar."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.collector.collect import Collected, CollectError, Collector, NotYet
from stockpicker.collector.package import find_package, package_id
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Symbol
from stockpicker.data.capture import Pacing
from stockpicker.data.fills import FillPrices, find_fill_prices
from stockpicker.data.priceset import find_price_set, save_price_set
from stockpicker.data.source import SourceError
from stockpicker.data.store import MarketStore
from stockpicker.research.researchset import find_research_set
from stockpicker.universe.builder import ResolvedUniverse, find_resolved
from stockpicker.universe.definition import UniverseDefinition, load_universe
from tests.conftest import write
from tests.stockpicker.data.fakes import (
    AAPL,
    KO,
    MSFT,
    FakeEarnings,
    FakeMarket,
    FakeOpens,
    FakeSource,
    FakeTime,
    bar,
    history,
)
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, install

REPO = Path(__file__).resolve().parents[3]
# XNYS in early December 2026: sessions open 14:30 and close 21:00 UTC; ticks are at 13:30.
CLOSES = [
    datetime(2026, 11, 24, 21, tzinfo=UTC),
    datetime(2026, 11, 25, 21, tzinfo=UTC),
    datetime(2026, 11, 27, 18, tzinfo=UTC),  # Thanksgiving week: the 26th is a holiday
    datetime(2026, 11, 30, 21, tzinfo=UTC),
    *(datetime(2026, 12, day, 21, tzinfo=UTC) for day in (1, 2, 3)),
]
TUESDAY = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
WEDNESDAY = TUESDAY + timedelta(days=1)
THURSDAY = WEDNESDAY + timedelta(days=1)
HOUR = timedelta(hours=1)
FRIDAY_OPEN = datetime(2026, 12, 4, 14, 30, tzinfo=UTC)


def opening(at: datetime) -> datetime:
    """The open of the session a tick fills in: an hour after the tick."""
    return at + HOUR


def universe(tmp_path: Path, msft_left: str = "") -> UniverseDefinition:
    left = f', left = "{msft_left}"' if msft_left else ""
    root = tmp_path / "universes" / "small"
    settings = (REPO / "universes" / "starter" / "universe.toml").read_text(encoding="utf-8")
    write(
        root,
        {
            "universe.toml": settings,
            "members.toml": 'valid_from = "2026-10-01T00:00:00Z"\nmembers = [\n'
            '  { symbol = "AAPL", joined = "2026-10-01T00:00:00Z" },\n'
            f'  {{ symbol = "MSFT", joined = "2026-10-01T00:00:00Z"{left} }},\n]\n',
        },
    )
    return load_universe(root)


def market() -> FakeMarket:
    bars = {
        symbol: history(*(bar(close, str(base + n)) for n, close in enumerate(CLOSES)))
        for symbol, base in ((AAPL, 100), (MSFT, 200))
    }
    opens = {
        opening(at): {AAPL: Decimal(f"10{n}.5"), MSFT: Decimal(f"20{n}.5")}
        for n, at in enumerate((TUESDAY, WEDNESDAY, THURSDAY))
    }
    return FakeMarket(FakeSource(bars), FakeOpens(opens))


def collector(
    data: DataDir, definition: UniverseDefinition, source: FakeMarket, now: datetime
) -> tuple[Collector, FakeTime]:
    time = FakeTime(now)

    def opened(calendar: TradingCalendar) -> FakeMarket:
        return source

    return Collector(data, definition, opened, Pacing(time.now, time.sleep)), time


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def sessions(claude: FakeClaude) -> int:
    return len(claude.research_calls()) + len(claude.review_calls())


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    return install(tmp_path, monkeypatch, "ok")


def test_a_past_package_names_its_three_ids_and_gets_its_fill_prices_in_one_pass(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path)
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    got = collected.collect(TUESDAY)

    package = got.package
    resolved = find_resolved(data, "small", TUESDAY)
    prices = find_price_set(data, "small", TUESDAY)
    research = find_research_set(data, "small", TUESDAY, definition.research.digest())
    assert resolved is not None
    assert prices is not None
    assert research is not None
    assert (package.universe_id, package.price_set, package.research_set) == (
        resolved.id,
        prices.id,
        research.id,
    )
    assert package.id == package_id("small", resolved.id, prices.id, research.id)
    assert package.id.startswith("small-")
    assert (package.symbols, package.held) == ((AAPL, MSFT), ())
    assert find_package(data, "small", TUESDAY, definition.research.digest()) == package
    # Bars up to the cutoff only, though the capture fetched later ones.
    assert prices.bars[AAPL][-1].event_time == datetime(2026, 11, 30, 21, tzinfo=UTC)
    assert all(b.event_time < TUESDAY for rows in prices.bars.values() for b in rows)
    assert isinstance(got.fills, FillPrices)
    assert got.fills.session_open == opening(TUESDAY)
    assert got.fills.opens == {AAPL: Decimal("100.5"), MSFT: Decimal("200.5")}
    # This tick's feeds and the earlier ticks' (never collected) as gaps.
    assert research.ticks[0] == TUESDAY
    assert len(research.ticks) == 1 + definition.research.feed_lookback
    assert research.ticks[1] == datetime(2026, 11, 30, 13, 30, tzinfo=UTC)

    before, ran, fetched = sizes(data), sessions(claude), len(source.bars.calls)
    assert collected.collect(TUESDAY) == got
    assert sizes(data) == before
    assert sessions(claude) == ran
    assert (len(source.bars.calls), len(source.opens.calls)) == (fetched, 1)


def test_a_dropped_symbol_stays_in_the_next_price_set_and_fill_prices(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path, msft_left="2026-12-02T00:00:00Z")
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    collected.collect(TUESDAY)
    researched = len(claude.research_calls())

    got = collected.collect(WEDNESDAY)
    resolved = find_resolved(data, "small", WEDNESDAY)
    assert resolved is not None
    assert resolved.symbols == (AAPL,)
    assert (got.package.symbols, got.package.held) == ((AAPL, MSFT), (MSFT,))
    prices = find_price_set(data, "small", WEDNESDAY)
    assert prices is not None
    assert sorted(prices.bars) == [AAPL, MSFT]
    assert isinstance(got.fills, FillPrices)
    assert sorted(got.fills.opens) == [AAPL, MSFT]
    # Held, so priced, but not researched.
    later = claude.research_calls()[researched:]
    assert sorted(call["subject"] for call in later) == ["AAPL ticker feed", "Market feed"]
    research = find_research_set(data, "small", WEDNESDAY, definition.research.digest())
    assert research is not None
    assert set(research.feeds[0].tickers) == {AAPL}


def test_the_current_instant_has_no_fill_prices_before_the_open_and_gets_them_after(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    # The bars were captured before the cutoff; only those count for the current instant.
    MarketStore(data).write(source.bars.histories, THURSDAY - HOUR, "fake")
    collected, time = collector(data, universe(tmp_path), source, THURSDAY + timedelta(minutes=5))
    got = collected.collect(THURSDAY)
    assert got.fills == NotYet(
        opening(THURSDAY), "the session opening 2026-12-03T14:30:00Z has not opened"
    )
    assert find_fill_prices(data, "small", THURSDAY) is None
    assert not list(data.root.glob("fills/*"))
    assert source.opens.calls == []
    prices = find_price_set(data, "small", THURSDAY)
    assert prices is not None
    assert prices.bars[MSFT][-1].event_time == datetime(2026, 12, 2, 21, tzinfo=UTC)

    time.current = opening(THURSDAY) + timedelta(minutes=20)
    fills = collected.fills(THURSDAY)
    assert isinstance(fills, FillPrices)
    assert fills.opens == {AAPL: Decimal("102.5"), MSFT: Decimal("202.5")}
    ran = sessions(claude)
    assert collected.collect(THURSDAY) == Collected(got.package, fills)
    assert sessions(claude) == ran


class SlowEarnings(FakeEarnings):
    """Earnings dates that move the fake clock on when asked, as if research ran long."""

    def __init__(self, time: FakeTime, then: datetime):
        super().__init__({})
        self.time, self.then = time, then

    def earnings_dates(self, symbols: Sequence[Symbol]) -> dict[Symbol, tuple[datetime, ...]]:
        self.time.current = self.then
        return super().earnings_dates(symbols)


def test_fill_prices_go_by_the_time_after_research_not_before(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    MarketStore(data).write(source.bars.histories, THURSDAY - HOUR, "fake")
    collected, time = collector(data, universe(tmp_path), source, THURSDAY + timedelta(minutes=5))
    # Research starts with the earnings refresh and here runs past the open.
    source.earnings = SlowEarnings(time, opening(THURSDAY) + timedelta(minutes=20))
    got = collected.collect(THURSDAY)
    assert isinstance(got.fills, FillPrices)
    assert got.fills.session_open == opening(THURSDAY)


def test_an_interrupted_collection_resumes_from_what_it_saved(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path)
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    got = collected.collect(TUESDAY)
    # As if it stopped after the research set, before the package was filed.
    for path in data.root.glob("packages/*"):
        path.unlink()
    ran, fetched = sessions(claude), len(source.bars.calls)
    assert collected.collect(TUESDAY) == got
    assert (sessions(claude), len(source.bars.calls)) == (ran, fetched)


class FailingOnce(FakeEarnings):
    """Earnings dates whose first fetch fails, as if the collection stopped there."""

    def __init__(self) -> None:
        super().__init__({})
        self.failed = False

    def earnings_dates(self, symbols: Sequence[Symbol]) -> dict[Symbol, tuple[datetime, ...]]:
        if not self.failed:
            self.failed = True
            raise SourceError("the network is down")
        return super().earnings_dates(symbols)


def test_a_price_set_saved_without_its_package_still_holds_and_orders_symbols(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    source.earnings = FailingOnce()
    definition = universe(tmp_path, msft_left="2026-12-02T00:00:00Z")
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    with pytest.raises(SourceError):
        collected.collect(TUESDAY)
    assert find_price_set(data, "small", TUESDAY) is not None
    assert not list(data.root.glob("packages/*"))
    with pytest.raises(CollectError, match="no package at 2026-12-01T13:30:00Z"):
        collected.fills(TUESDAY)

    # Tuesday's price set covers MSFT, so Wednesday's does too, package or not.
    assert collected.collect(WEDNESDAY).package.held == (MSFT,)
    assert collected.collect(TUESDAY).package.symbols == (AAPL, MSFT)


def test_other_research_settings_make_another_package_over_the_same_price_set(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path)
    first = collector(data, definition, source, FRIDAY_OPEN)[0].collect(TUESDAY).package
    fetched = len(source.bars.calls)
    shorter = replace(definition, research=replace(definition.research, feed_lookback=2))
    second = collector(data, shorter, source, FRIDAY_OPEN)[0].collect(TUESDAY).package
    assert second.price_set == first.price_set
    assert second.research_set != first.research_set
    assert second.id != first.id
    assert len(source.bars.calls) == fetched


def test_a_member_the_capture_cannot_fetch_fails_and_saves_no_price_set_or_package(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    source.bars.fail = {0, 1, 2}  # the first try and both retries
    collected, _ = collector(data, universe(tmp_path), source, FRIDAY_OPEN)
    with pytest.raises(
        CollectError,
        match=r"no bar of AAPL, MSFT for the last session"
        r" closing by 2026-12-01T13:30:00Z would be served",
    ):
        collected.collect(TUESDAY)
    assert not list(data.root.glob("prices/*"))
    assert not list(data.root.glob("packages/*"))
    assert sessions(claude) == 0

    # Once the source answers, the same instant is collected whole.
    got = collected.collect(TUESDAY)
    prices = find_price_set(data, "small", TUESDAY)
    assert prices is not None
    assert prices.missing == ()
    assert got.package.price_set == prices.id


def test_a_current_instant_with_a_member_captured_only_after_its_cutoff_fails(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    MarketStore(data).write({AAPL: source.bars.histories[AAPL]}, THURSDAY - HOUR, "fake")
    collected, time = collector(data, universe(tmp_path), source, THURSDAY + timedelta(minutes=5))
    with pytest.raises(CollectError, match=r"no bar of MSFT for the last session closing by"):
        collected.collect(THURSDAY)
    assert not list(data.root.glob("prices/*"))
    assert sessions(claude) == 0

    # Once the session has opened, the instant is past and the late capture counts.
    time.current = opening(THURSDAY) + timedelta(minutes=20)
    got = collected.collect(THURSDAY)
    prices = find_price_set(data, "small", THURSDAY)
    assert prices is not None
    assert prices.bars[MSFT][-1].event_time == datetime(2026, 12, 2, 21, tzinfo=UTC)
    assert isinstance(got.fills, FillPrices)


def test_a_member_the_source_has_no_bar_for_is_served_without_it(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    halted = datetime(2026, 11, 30, 21, tzinfo=UTC)
    msft = source.bars.histories[MSFT]
    source.bars.histories[MSFT] = history(*(b for b in msft.bars if b.event_time != halted))
    collector(data, universe(tmp_path), source, FRIDAY_OPEN)[0].collect(TUESDAY)
    prices = find_price_set(data, "small", TUESDAY)
    assert prices is not None
    assert prices.bars[MSFT][-1].event_time == datetime(2026, 11, 27, 18, tzinfo=UTC)


def test_a_halted_member_at_the_current_instant_is_served_without_its_last_bar(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    halted = datetime(2026, 12, 2, 21, tzinfo=UTC)
    msft = source.bars.histories[MSFT]
    source.bars.histories[MSFT] = history(*(b for b in msft.bars if b.event_time != halted))
    MarketStore(data).write(source.bars.histories, THURSDAY - HOUR, "fake")
    collected, _ = collector(data, universe(tmp_path), source, THURSDAY + timedelta(minutes=5))
    collected.collect(THURSDAY)
    prices = find_price_set(data, "small", THURSDAY)
    assert prices is not None
    assert prices.bars[MSFT][-1].event_time == datetime(2026, 12, 1, 21, tzinfo=UTC)
    assert prices.bars[AAPL][-1].event_time == halted


def test_an_earlier_instant_a_later_package_could_not_value_is_refused(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path, msft_left="2026-12-02T00:00:00Z")
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    collected.collect(WEDNESDAY)
    with pytest.raises(
        CollectError,
        match=r"the price set at 2026-12-02T13:30:00Z, collected first, does not cover MSFT,"
        r" which 2026-12-01T13:30:00Z would; collect a universe's instants oldest first",
    ):
        collected.collect(TUESDAY)
    assert find_price_set(data, "small", TUESDAY) is None


def test_an_earlier_instant_with_the_same_symbols_may_be_collected_later(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    collected, _ = collector(DataDir(data_dir), universe(tmp_path), market(), FRIDAY_OPEN)
    collected.collect(WEDNESDAY)
    assert collected.collect(TUESDAY).package.symbols == (AAPL, MSFT)


def test_a_stale_held_symbol_never_pushes_the_capture_start_back(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    old = datetime(2026, 9, 1, 20, tzinfo=UTC)
    MarketStore(data).write({KO: history(bar(old, "60"))}, old + HOUR, "fake")
    monday = TUESDAY - timedelta(days=1)
    earlier = ResolvedUniverse("universes/x:1", "small", monday, "small-11111111", (AAPL,))
    save_price_set(MarketStore(data), earlier, [AAPL, KO], past=True)
    collector(data, universe(tmp_path), source, FRIDAY_OPEN)[0].collect(TUESDAY)
    assert source.bars.calls[0] == ([AAPL, KO, MSFT], TUESDAY - timedelta(days=30))


def test_a_held_symbol_the_source_no_longer_serves_does_not_fail_the_collection(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path, msft_left="2026-12-02T00:00:00Z")
    collected, _ = collector(data, definition, source, FRIDAY_OPEN)
    collected.collect(TUESDAY)
    del source.bars.histories[MSFT]
    got = collected.collect(WEDNESDAY)
    assert got.package.held == (MSFT,)
    prices = find_price_set(data, "small", WEDNESDAY)
    assert prices is not None
    assert MSFT in prices.bars


def test_an_instant_beyond_the_window_fails_and_writes_nothing(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    collected, _ = collector(data, universe(tmp_path), source, FRIDAY_OPEN)
    old = datetime(2026, 11, 2, 14, 30, tzinfo=UTC) - HOUR
    with pytest.raises(
        CollectError,
        match=r"2026-11-02T13:30:00Z is beyond universe small's collection window of 4w2d",
    ):
        collected.collect(old)
    assert sizes(data) == {}
    assert sessions(claude) == 0
    assert source.bars.calls == []


def test_a_saved_package_is_returned_once_beyond_the_window(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data = DataDir(data_dir)
    definition = universe(tmp_path)
    collected, time = collector(data, definition, market(), FRIDAY_OPEN)
    got = collected.collect(TUESDAY)
    before = sizes(data)
    time.current = FRIDAY_OPEN + timedelta(days=60)
    assert collected.collect(TUESDAY) == got
    assert sizes(data) == before


def test_an_instant_that_is_not_a_tick_or_not_yet_come_is_refused(
    tmp_path: Path, data_dir: Path
) -> None:
    data = DataDir(data_dir)
    collected, _ = collector(data, universe(tmp_path), market(), FRIDAY_OPEN)
    with pytest.raises(CollectError, match="is not a tick of universe small's cadence"):
        collected.collect(TUESDAY + timedelta(minutes=1))
    with pytest.raises(CollectError, match="2026-12-07T14:30:00Z has not come yet"):
        collected.collect(datetime(2026, 12, 7, 14, 30, tzinfo=UTC))
    with pytest.raises(CollectError, match="no package at 2026-12-01T13:30:00Z; collect it first"):
        collected.fills(TUESDAY)
    assert sizes(data) == {}


def test_check_refuses_what_collect_would_refuse_at_once_and_writes_nothing(
    tmp_path: Path, data_dir: Path, claude: FakeClaude
) -> None:
    data, source = DataDir(data_dir), market()
    collected, time = collector(data, universe(tmp_path), source, FRIDAY_OPEN)
    old = datetime(2026, 11, 2, 14, 30, tzinfo=UTC) - HOUR
    with pytest.raises(CollectError, match="beyond universe small's collection window"):
        collected.check(old)
    with pytest.raises(CollectError, match="is not a tick of universe small's cadence"):
        collected.check(TUESDAY + timedelta(minutes=1))
    with pytest.raises(CollectError, match="2026-12-07T14:30:00Z has not come yet"):
        collected.check(datetime(2026, 12, 7, 14, 30, tzinfo=UTC))
    collected.check(TUESDAY)
    assert sizes(data) == {}
    assert sessions(claude) == 0
    assert source.bars.calls == []
    # A saved package passes once the window has moved past it.
    collected.collect(TUESDAY)
    time.current = FRIDAY_OPEN + timedelta(days=60)
    collected.check(TUESDAY)
