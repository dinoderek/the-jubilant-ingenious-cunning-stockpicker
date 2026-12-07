from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import CONTENT_ID
from stockpicker.core.records import read_jsonl
from stockpicker.data import priceset
from stockpicker.data.priceset import (
    find_price_set,
    lacking_after,
    priced_before,
    save_price_set,
)
from stockpicker.data.served import ServedError
from stockpicker.data.store import MarketStore
from stockpicker.universe.builder import ResolvedUniverse
from tests.stockpicker.data.fakes import (
    AAPL,
    CLOSE_01,
    CLOSE_02,
    CLOSE_24,
    CLOSE_25,
    CLOSE_30,
    KO,
    MSFT,
    OPEN_30,
    bar,
    history,
    split,
)

HOUR = timedelta(hours=1)
CUTOFF = CLOSE_01 + HOUR


def universe(instant: datetime = CUTOFF) -> ResolvedUniverse:
    return ResolvedUniverse("universes/x:1", "small", instant, "small-3f2a91c0", (AAPL, MSFT))


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    market = MarketStore(DataDir(tmp_path).ensure())
    market.write(
        {
            AAPL: history(bar(CLOSE_24, "10"), bar(CLOSE_25, "11"), bar(CLOSE_30, "12")),
            MSFT: history(bar(CLOSE_24, "20"), bar(CLOSE_30, "21")),
        },
        CLOSE_30 + HOUR,
        "fake",
    )
    market.write(
        {AAPL: history(bar(CLOSE_01, "13")), MSFT: history(bar(CLOSE_01, "22"))}, CUTOFF, "fake"
    )
    # Fetched after the cutoff, though its session closed before it.
    market.write({AAPL: history(bar(CLOSE_01, "13.5"))}, CLOSE_02, "fake")
    # A bar for a session after the cutoff, fetched later.
    market.write({AAPL: history(bar(CLOSE_02, "14"))}, CLOSE_02 + HOUR, "fake")
    return market


def test_a_price_set_holds_each_symbols_bars_up_to_the_cutoff(store: MarketStore) -> None:
    found = save_price_set(store, universe(), [MSFT, AAPL], past=False)
    assert found.symbols == (AAPL, MSFT)
    assert [b.event_time for b in found.bars[AAPL]] == [CLOSE_24, CLOSE_25, CLOSE_30, CLOSE_01]
    assert [b.close for b in found.bars[MSFT]] == [20, 21, 22]
    assert found.missing == ()
    assert (found.universe, found.universe_id, found.instant) == ("small", "small-3f2a91c0", CUTOFF)
    assert CONTENT_ID.fullmatch(found.id)
    assert found.id.startswith("small-")
    assert found.pointer.startswith("prices/")
    assert find_price_set(store.data, "small", CUTOFF) == found


def test_the_current_instant_needs_a_bar_fetched_by_it(store: MarketStore) -> None:
    current = save_price_set(store, universe(), [AAPL], past=False)
    # The 13.5 bar was fetched after the cutoff, so the version fetched by it counts.
    assert current.bars[AAPL][-1].close == 13


def test_a_past_instant_ignores_fetch_time(store: MarketStore) -> None:
    past = save_price_set(store, universe(CLOSE_01), [AAPL, MSFT], past=True)
    assert past.bars[AAPL][-1].event_time == CLOSE_01
    assert past.bars[AAPL][-1].close == Decimal("13.5")  # the latest version, fetched later
    assert past.bars[MSFT][-1].close == 22
    # Fetch time is ignored, but event time is not: nothing after the cutoff shows.
    assert all(b.event_time <= CLOSE_01 for b in past.bars[AAPL])


def test_a_past_instant_read_as_current_sees_only_what_was_fetched_by_it(
    store: MarketStore,
) -> None:
    # Nothing was fetched by the 25th's close, so a current-style read finds no bar,
    # while a past-style read of the same instant finds the bars that had closed.
    current = save_price_set(store, universe(CLOSE_25), [AAPL], past=False)
    assert current.missing == (AAPL,)
    past = save_price_set(store, universe(CLOSE_25 + HOUR), [AAPL], past=True)
    assert [b.event_time for b in past.bars[AAPL]] == [CLOSE_24, CLOSE_25]


def test_prices_are_adjusted_as_of_the_cutoff(tmp_path: Path) -> None:
    store = MarketStore(DataDir(tmp_path).ensure())
    store.write(
        {
            AAPL: history(
                bar(CLOSE_25, "400", 100),
                bar(CLOSE_30, "101", 400),
                bar(CLOSE_01, "102"),
                actions=[split(OPEN_30, "4")],
            )
        },
        CLOSE_02,
        "fake",
    )
    before = save_price_set(store, universe(CLOSE_25 + HOUR), [AAPL], past=True)
    assert [(b.close, b.volume) for b in before.bars[AAPL]] == [
        (Decimal(400), 100)
    ]  # the split is later
    after = save_price_set(store, universe(CLOSE_01 + HOUR), [AAPL], past=True)
    assert [(b.close, b.volume) for b in after.bars[AAPL]] == [
        (Decimal(100), 400),
        (Decimal(101), 400),
        (Decimal(102), 1000),
    ]


def test_a_symbol_with_no_bar_is_listed_as_missing(store: MarketStore) -> None:
    found = save_price_set(store, universe(), [AAPL, KO], past=False)
    assert KO not in found.bars
    assert found.missing == (KO,)


def test_only_the_latest_bars_are_held(store: MarketStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(priceset, "HISTORY_BARS", 2)
    found = save_price_set(store, universe(), [AAPL], past=False)
    assert [b.event_time for b in found.bars[AAPL]] == [CLOSE_30, CLOSE_01]


def test_a_repeat_returns_the_saved_set_and_writes_nothing(store: MarketStore) -> None:
    first = save_price_set(store, universe(), [AAPL, MSFT], past=False)
    before = sizes(store.data)
    assert save_price_set(store, universe(), [AAPL, MSFT], past=False) == first
    assert sizes(store.data) == before


def test_a_changed_bar_never_rewrites_a_saved_set_and_a_new_instant_gets_a_new_id(
    store: MarketStore,
) -> None:
    first = save_price_set(store, universe(), [AAPL], past=False)
    store.write({AAPL: history(bar(CLOSE_01, "99"))}, CLOSE_02 + 2 * HOUR, "fake")
    before = sizes(store.data)
    assert save_price_set(store, universe(), [AAPL], past=False) == first
    assert sizes(store.data) == before
    revised = save_price_set(store, universe(CUTOFF + timedelta(minutes=1)), [AAPL], past=True)
    assert revised.bars[AAPL][-1].close == 99
    assert revised.id != first.id


def test_the_same_inputs_give_the_same_id_in_another_data_directory(
    store: MarketStore, tmp_path_factory: pytest.TempPathFactory
) -> None:
    other = MarketStore(DataDir(tmp_path_factory.mktemp("other")).ensure())
    other.write(
        {
            AAPL: history(bar(CLOSE_24, "10"), bar(CLOSE_25, "11"), bar(CLOSE_30, "12")),
            MSFT: history(bar(CLOSE_24, "20"), bar(CLOSE_30, "21")),
        },
        CLOSE_30 + HOUR,
        "fake",
    )
    other.write(
        {AAPL: history(bar(CLOSE_01, "13")), MSFT: history(bar(CLOSE_01, "22"))}, CUTOFF, "fake"
    )
    one = save_price_set(store, universe(), [AAPL, MSFT], past=False)
    two = save_price_set(other, universe(), [MSFT, AAPL], past=False)
    assert one.id == two.id


def test_a_price_set_needs_symbols(store: MarketStore) -> None:
    with pytest.raises(ServedError, match="at least one symbol"):
        save_price_set(store, universe(), [], past=False)


def test_a_record_that_is_not_a_price_set_is_reported(store: MarketStore) -> None:
    save_price_set(store, universe(), [AAPL], past=False)
    path = store.data.partition_path("prices", CUTOFF)
    (record,) = read_jsonl(path)
    path.write_text(path.read_text().replace('"schema":1', '"schema":9'), encoding="utf-8")
    with pytest.raises(ServedError, match="unknown price-set schema"):
        find_price_set(store.data, "small", CUTOFF)
    assert record["schema"] == 1


def test_a_repeat_for_other_symbols_is_refused(store: MarketStore) -> None:
    save_price_set(store, universe(), [AAPL, MSFT], past=False)
    with pytest.raises(ServedError, match="was saved for"):
        save_price_set(store, universe(), [AAPL], past=False)


def test_the_id_names_the_symbols_asked_for(tmp_path: Path) -> None:
    ids = []
    for name, asked in (("one", [AAPL]), ("two", [AAPL, KO])):
        market = MarketStore(DataDir(tmp_path / name).ensure())
        market.write({AAPL: history(bar(CLOSE_24, "10"))}, CLOSE_24 + HOUR, "fake")
        found = save_price_set(market, universe(CLOSE_25), asked, past=True)
        assert list(found.bars) == [AAPL]
        ids.append(found.id)
    assert ids[0] != ids[1]


def test_the_symbols_earlier_and_later_price_sets_cover_are_found(store: MarketStore) -> None:
    day = timedelta(days=1)
    save_price_set(store, universe(CUTOFF - 2 * day), [AAPL, MSFT], past=True)
    save_price_set(store, universe(CUTOFF - day), [AAPL, KO], past=True)
    save_price_set(store, universe(CUTOFF + day), [AAPL], past=True)
    data = store.data
    assert priced_before(data, "small", CUTOFF - 2 * day) == ()
    assert priced_before(data, "small", CUTOFF - day) == (AAPL, MSFT)
    assert priced_before(data, "small", CUTOFF) == (AAPL, KO, MSFT)
    assert priced_before(data, "large", CUTOFF) == ()
    assert lacking_after(data, "small", CUTOFF, [AAPL]) == {}
    assert lacking_after(data, "small", CUTOFF, [AAPL, KO, MSFT]) == {CUTOFF + day: (KO, MSFT)}
    assert lacking_after(data, "small", CUTOFF - 2 * day, [AAPL, MSFT]) == {
        CUTOFF - day: (MSFT,),
        CUTOFF + day: (MSFT,),
    }
