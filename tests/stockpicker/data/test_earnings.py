from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.data.earnings import EarningsRefresh, earnings_as_of, refresh_earnings
from stockpicker.data.served import ServedError
from tests.stockpicker.data.fakes import AAPL, KO, MSFT, FakeEarnings

JULY = datetime(2026, 7, 30, 20, tzinfo=UTC)
NOVEMBER = datetime(2026, 11, 2, 21, tzinfo=UTC)
JANUARY = datetime(2027, 1, 28, 21, tzinfo=UTC)
TODAY = datetime(2026, 12, 6, 12, tzinfo=UTC)


@pytest.fixture
def data(tmp_path: Path) -> DataDir:
    return DataDir(tmp_path).ensure()


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def test_dates_are_read_as_of_an_instant_and_never_show_a_later_one(data: DataDir) -> None:
    source = FakeEarnings({AAPL: [JANUARY, JULY, NOVEMBER]})
    assert refresh_earnings(data, source, [AAPL], TODAY) == EarningsRefresh((AAPL,), ())
    assert earnings_as_of(data, AAPL, TODAY) == (JULY, NOVEMBER)
    assert earnings_as_of(data, AAPL, JULY - timedelta(seconds=1)) == ()
    assert earnings_as_of(data, AAPL, JULY) == (JULY,)
    assert earnings_as_of(data, AAPL, JANUARY) == (JULY, NOVEMBER, JANUARY)


def test_a_symbol_never_fetched_has_no_answer_and_a_missing_one_is_reported(data: DataDir) -> None:
    source = FakeEarnings({AAPL: [JULY], KO: []})
    refreshed = refresh_earnings(data, source, [KO, MSFT, AAPL], TODAY)
    assert refreshed == EarningsRefresh((AAPL,), (KO, MSFT))
    assert earnings_as_of(data, MSFT, TODAY) is None
    assert earnings_as_of(data, KO, TODAY) is None


def test_a_repeat_writes_nothing_and_a_change_files_a_new_record(data: DataDir) -> None:
    source = FakeEarnings({AAPL: [JULY, NOVEMBER]})
    refresh_earnings(data, source, [AAPL], TODAY)
    before = sizes(data)
    assert refresh_earnings(data, source, [AAPL], TODAY + timedelta(days=1)) == EarningsRefresh(
        (), ()
    )
    assert sizes(data) == before
    source.dates[AAPL] = (JULY, NOVEMBER, JANUARY)
    assert refresh_earnings(data, source, [AAPL], TODAY + timedelta(days=2)).written == (AAPL,)
    assert earnings_as_of(data, AAPL, JANUARY) == (JULY, NOVEMBER, JANUARY)
    assert earnings_as_of(data, AAPL, TODAY) == (JULY, NOVEMBER)


def test_the_newest_record_wins_across_partitions(data: DataDir) -> None:
    source = FakeEarnings({AAPL: [JULY]})
    refresh_earnings(data, source, [AAPL], TODAY - timedelta(days=30))
    source.dates[AAPL] = (JULY, NOVEMBER)
    refresh_earnings(data, source, [AAPL], TODAY)
    assert len(list((data.root / "earnings").iterdir())) == 2
    assert earnings_as_of(data, AAPL, TODAY) == (JULY, NOVEMBER)


def test_dates_are_filed_oldest_first_whatever_order_the_source_gave(data: DataDir) -> None:
    refresh_earnings(data, FakeEarnings({AAPL: [NOVEMBER, JULY]}), [AAPL], TODAY)
    (path,) = (data.root / "earnings").iterdir()
    assert '"dates":["2026-07-30T20:00:00Z","2026-11-02T21:00:00Z"]' in path.read_text()


def test_a_record_that_is_not_earnings_is_reported(data: DataDir) -> None:
    refresh_earnings(data, FakeEarnings({AAPL: [JULY]}), [AAPL], TODAY)
    (path,) = (data.root / "earnings").iterdir()
    path.write_text(path.read_text().replace('"schema":1', '"schema":10'), encoding="utf-8")
    with pytest.raises(ServedError, match="unknown earnings schema 10"):
        earnings_as_of(data, AAPL, TODAY)
