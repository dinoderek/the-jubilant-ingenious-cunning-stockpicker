"""`sp package show` over records filed in the temporary data directory."""

import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.collector.package import Package, file_package
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.data.fills import FillPriceRecorder
from stockpicker.data.priceset import save_price_set
from stockpicker.data.store import MarketStore
from stockpicker.research.researchset import build_research_set
from stockpicker.universe.builder import MembershipBuilder, resolve
from stockpicker.universe.definition import load_universe
from stockpicker.universe.membership import Member, Membership
from tests.stockpicker.data.fakes import AAPL, CLOSE_30, KO, MSFT, FakeOpens, bar, history

AT = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
OPEN = AT + timedelta(hours=1)
START = datetime(2026, 11, 1, tzinfo=UTC)
STARTER = Path(__file__).resolve().parents[3] / "universes" / "starter"


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def package(data: DataDir) -> Package:
    members = tuple(Member(s, START, None) for s in (AAPL, MSFT))
    universe = resolve(data, MembershipBuilder("small", Membership(START, members)), AT)
    store = MarketStore(data)
    store.write({AAPL: history(bar(CLOSE_30, "10")), MSFT: history(bar(CLOSE_30, "20"))}, AT, "x")
    prices = save_price_set(store, universe, [AAPL, MSFT, KO], past=True)
    research = build_research_set(
        data, universe, load_universe(STARTER).research, [AT - timedelta(days=1)]
    )
    return file_package(data, universe, prices, research)


def test_a_package_prints_what_each_record_it_names_holds(data_dir: Path) -> None:
    data = DataDir(data_dir)
    saved = package(data)
    status, text = sp("package", "show", saved.id)
    assert status == 0
    lines = text.splitlines()
    assert lines[:8] == [
        f"package {saved.id}: small at 2026-12-01T13:30:00Z",
        f"universe {saved.universe_id}: AAPL, MSFT",
        f"price set {saved.price_set}: 3 symbols",
        "  held: KO",
        "  missing: KO",
        f"research set {saved.research_set}: feeds of 2 ticks, 0 company files, 0 items dropped",
        "  withheld: AAPL, MSFT",
        "  gaps: 2",
    ]
    assert lines[8:10] == [
        "    market_feed market at 2026-12-01T13:30:00Z: missing:"
        " no output was filed for it at that tick",
        "    market_feed market at 2026-11-30T13:30:00Z: missing:"
        " no output was filed for it at that tick",
    ]
    assert lines[10:] == ["fill prices: not saved yet"]

    calendar = TradingCalendar("XNYS", start=START)
    fills = FillPriceRecorder(
        data, FakeOpens({OPEN: {AAPL: Decimal(11), MSFT: Decimal(21)}}), calendar
    )
    fills.record("small", AT, [AAPL, KO, MSFT], OPEN + timedelta(hours=1))
    assert sp("package", "show", saved.id)[1].splitlines()[10:] == [
        "fill prices: the session opening 2026-12-01T14:30:00Z, from fake",
        "  missing: KO",
    ]


def test_an_unknown_id_exits_1_naming_it(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    DataDir(data_dir).ensure()
    assert sp("package", "show", "small-00000000") == (1, "")
    assert capsys.readouterr().err == "sp package: no package 'small-00000000'\n"


def test_a_package_whose_records_are_missing_is_reported(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = DataDir(data_dir)
    saved = package(data)
    for path in data.root.glob("prices/*"):
        path.unlink()
    assert sp("package", "show", saved.id) == (1, "")
    assert "a record the package names is not saved" in capsys.readouterr().err


def test_a_corrupt_package_is_reported(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = DataDir(data_dir)
    saved = package(data)
    path = data.partition_path("packages", AT)
    path.write_text(path.read_text().replace('"schema":1', '"schema":99'), encoding="utf-8")
    assert sp("package", "show", saved.id) == (1, "")
    assert "not a package: unknown package schema 99" in capsys.readouterr().err


def test_a_package_naming_other_records_is_reported(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = DataDir(data_dir)
    saved = package(data)
    path = data.partition_path("packages", AT)
    path.write_text(path.read_text().replace(saved.price_set, "other-ffffffff0"), encoding="utf-8")
    assert sp("package", "show", saved.id) == (1, "")
    assert "the saved records are not the ones it names" in capsys.readouterr().err
