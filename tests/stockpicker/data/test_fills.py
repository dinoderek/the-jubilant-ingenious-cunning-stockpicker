from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Symbol
from stockpicker.data.fills import (
    SETTLE,
    FillPriceRecorder,
    PendingError,
    find_fill_prices,
    next_open,
)
from stockpicker.data.served import ServedError
from stockpicker.data.source import SourceError
from tests.stockpicker.data.fakes import AAPL, KO, MSFT, OPEN_30, FakeOpens

HOUR = timedelta(hours=1)
TICK = OPEN_30 - HOUR  # the cutoff: 08:30 New York, an hour before the open
OPEN_27 = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
NOW = OPEN_30 + timedelta(minutes=5)
SETTLED = OPEN_30 + SETTLE


@pytest.fixture(scope="module")
def calendar() -> TradingCalendar:
    return TradingCalendar("XNYS", start=datetime(2026, 11, 20, tzinfo=UTC))


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def recorder(
    tmp_path: Path, calendar: TradingCalendar, opens: dict[Symbol, Decimal] | None = None
) -> tuple[FillPriceRecorder, FakeOpens]:
    source = FakeOpens({OPEN_30: opens or {AAPL: Decimal("101.5"), MSFT: Decimal("200")}})
    return FillPriceRecorder(DataDir(tmp_path).ensure(), source, calendar), source


def test_the_next_open_is_the_first_session_opening_after_the_instant(
    calendar: TradingCalendar,
) -> None:
    assert next_open(calendar, TICK) == OPEN_30
    # Thanksgiving week: the 26th is a holiday, so after the 25th's close comes the 27th.
    assert next_open(calendar, datetime(2026, 11, 25, 22, tzinfo=UTC)) == OPEN_27
    assert next_open(calendar, OPEN_30 - timedelta(seconds=1)) == OPEN_30
    assert next_open(calendar, OPEN_30) == OPEN_30 + timedelta(days=1)


def test_the_calendars_end_is_reported(calendar: TradingCalendar) -> None:
    with pytest.raises(ServedError, match="no session opening after"):
        next_open(TradingCalendar("XNYS", end=OPEN_30), OPEN_30 + timedelta(days=400))


def test_fill_prices_record_each_symbols_open_and_list_a_symbol_without_one(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, source = recorder(tmp_path, calendar)
    saved = fills.record("small", TICK, [MSFT, KO, AAPL], SETTLED)
    assert saved.opens == {AAPL: Decimal("101.5"), MSFT: Decimal(200)}
    assert saved.missing == (KO,)
    assert (saved.universe, saved.instant, saved.session_open) == ("small", TICK, OPEN_30)
    assert saved.source == "fake"
    assert saved.pointer.startswith("fills/")
    assert source.calls == [([AAPL, KO, MSFT], OPEN_30)]
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) == saved


def test_a_repeat_returns_the_saved_record_writes_nothing_and_asks_nobody(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, source = recorder(tmp_path, calendar)
    first = fills.record("small", TICK, [AAPL, MSFT], NOW)
    before = sizes(DataDir(tmp_path))
    assert fills.record("small", TICK, [AAPL, MSFT], NOW + HOUR) == first
    assert sizes(DataDir(tmp_path)) == before
    assert len(source.calls) == 1


def test_a_universe_and_an_instant_each_have_their_own_record(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, _ = recorder(tmp_path, calendar)
    small = fills.record("small", TICK, [AAPL], NOW)
    assert find_fill_prices(DataDir(tmp_path), "large", TICK) is None
    assert find_fill_prices(DataDir(tmp_path), "small", TICK + timedelta(minutes=1)) is None
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) == small


def test_nothing_is_saved_before_the_session_has_opened(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, source = recorder(tmp_path, calendar)
    with pytest.raises(PendingError, match="has not opened"):
        fills.record("small", TICK, [AAPL], OPEN_30 - timedelta(seconds=1))
    assert source.calls == []
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) is None


def test_nothing_is_saved_when_no_symbol_has_an_open(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, _ = recorder(tmp_path, calendar, opens={KO: Decimal(60)})
    # Before the open has settled, none may have printed yet; after it, that is a failure.
    with pytest.raises(PendingError, match="2 symbols have no opening price yet"):
        fills.record("small", TICK, [AAPL, MSFT], NOW)
    with pytest.raises(ServedError, match="no symbol has an opening price") as raised:
        fills.record("small", TICK, [AAPL, MSFT], SETTLED)
    assert not isinstance(raised.value, PendingError)
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) is None
    assert not (DataDir(tmp_path).root / "fills").exists() or not any(
        (DataDir(tmp_path).root / "fills").iterdir()
    )


def test_a_record_that_is_not_fill_prices_is_reported(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, _ = recorder(tmp_path, calendar)
    fills.record("small", TICK, [AAPL], NOW)
    path = DataDir(tmp_path).partition_path("fills", TICK)
    path.write_text(path.read_text().replace('"101.5"', '"-1"'), encoding="utf-8")
    with pytest.raises(ServedError, match="must be positive"):
        find_fill_prices(DataDir(tmp_path), "small", TICK)
    assert format_instant(TICK) in path.read_text()


def test_a_gap_is_not_saved_until_the_open_has_settled(
    tmp_path: Path, calendar: TradingCalendar
) -> None:
    fills, source = recorder(tmp_path, calendar)
    with pytest.raises(PendingError, match="1 symbols have no opening price yet"):
        fills.record("small", TICK, [AAPL, KO], SETTLED - timedelta(seconds=1))
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) is None
    # A symbol that printed meanwhile makes the record whole, with nothing missing.
    source.opens[OPEN_30] = {AAPL: Decimal(101), KO: Decimal(60)}
    saved = fills.record("small", TICK, [AAPL, KO], SETTLED - timedelta(seconds=1))
    assert saved.missing == ()


def test_a_failed_fetch_saves_nothing(tmp_path: Path, calendar: TradingCalendar) -> None:
    class Failing:
        name = "fake"

        def opening_prices(
            self, symbols: Sequence[Symbol], session_open: datetime
        ) -> dict[Symbol, Decimal]:
            raise SourceError("rate limited")

    fills = FillPriceRecorder(DataDir(tmp_path).ensure(), Failing(), calendar)
    with pytest.raises(SourceError):
        fills.record("small", TICK, [AAPL], SETTLED)
    assert find_fill_prices(DataDir(tmp_path), "small", TICK) is None


def test_a_repeat_for_other_symbols_is_refused(tmp_path: Path, calendar: TradingCalendar) -> None:
    fills, _ = recorder(tmp_path, calendar)
    fills.record("small", TICK, [AAPL, MSFT], NOW)
    with pytest.raises(ServedError, match="were saved for"):
        fills.record("small", TICK, [AAPL], NOW)
