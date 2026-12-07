"""Package manifests: filed once, found by key or ID, and the symbols earlier ones priced."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.collector.package import (
    PackageError,
    file_package,
    find_package,
    held_before,
    package_by_id,
    package_id,
)
from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import CONTENT_ID
from stockpicker.core.types import Symbol
from stockpicker.data.priceset import PriceSet
from stockpicker.research.researchset import ResearchSet
from stockpicker.universe.builder import ResolvedUniverse

AT = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
AAPL, MSFT, KO = Symbol("AAPL"), Symbol("MSFT"), Symbol("KO")


def parts(
    at: datetime = AT, members: tuple[Symbol, ...] = (AAPL,), priced: tuple[Symbol, ...] = (AAPL,)
) -> tuple[ResolvedUniverse, PriceSet, ResearchSet]:
    universe = ResolvedUniverse("universes/x:1", "small", at, "small-11111111", members)
    prices = PriceSet("prices/x:1", "small", "small-11111111", at, "small-22222222", priced, {}, ())
    research = ResearchSet(
        "researchsets/x:1",
        "small",
        "small-11111111",
        at,
        "s1",
        "small-33333333",
        (at,),
        (),
        {},
        (),
        (),
        (),
    )
    return universe, prices, research


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def test_a_package_names_its_three_ids_and_is_filed_once(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    package = file_package(data, *parts(priced=(AAPL, KO)))
    assert (package.universe_id, package.price_set, package.research_set) == (
        "small-11111111",
        "small-22222222",
        "small-33333333",
    )
    assert package.id == package_id("small", "small-11111111", "small-22222222", "small-33333333")
    assert CONTENT_ID.fullmatch(package.id)
    assert (package.symbols, package.held, package.settings) == ((AAPL, KO), (KO,), "s1")
    assert package.pointer.startswith("packages/")
    before = sizes(data)
    assert file_package(data, *parts(priced=(AAPL, KO))) == package
    assert sizes(data) == before
    assert find_package(data, "small", AT, "s1") == package
    assert find_package(data, "small", AT, "s2") is None
    assert package_by_id(data, package.id) == package
    assert package_by_id(data, "small-00000000") is None


def test_an_id_changes_with_any_of_the_three() -> None:
    one = package_id("small", "small-11111111", "small-22222222", "small-33333333")
    assert one != package_id("small", "small-11111111", "small-22222222", "small-44444444")
    assert one != package_id("small", "small-11111111", "small-44444444", "small-33333333")
    assert one != package_id("small", "small-44444444", "small-22222222", "small-33333333")


def test_parts_of_other_universes_or_instants_are_refused(tmp_path: Path) -> None:
    universe, prices, research = parts()
    later = AT + timedelta(days=1)
    for wrong in (
        (universe, replace(prices, instant=later), research),
        (universe, prices, replace(research, universe="large")),
        (universe, replace(prices, universe_id="small-99999999"), research),
    ):
        with pytest.raises(PackageError, match="one resolved universe at one instant"):
            file_package(DataDir(tmp_path), *wrong)
    assert sizes(DataDir(tmp_path)) == {}


def test_held_symbols_are_those_every_earlier_package_priced(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    day = timedelta(days=1)
    file_package(data, *parts(AT, (AAPL, MSFT), (AAPL, MSFT)))
    file_package(data, *parts(AT + day, (AAPL,), (AAPL, KO)))
    file_package(data, *parts(AT + 3 * day, (Symbol("NVDA"),), (Symbol("NVDA"),)))
    assert held_before(data, "small", AT) == ()
    assert held_before(data, "small", AT + day) == (AAPL, MSFT)
    assert held_before(data, "small", AT + 2 * day) == (AAPL, KO, MSFT)
    assert held_before(data, "large", AT + 2 * day) == ()


def test_a_record_that_is_not_a_package_is_an_error(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    file_package(data, *parts())
    path = data.partition_path("packages", AT)
    path.write_text(path.read_text().replace('"schema":1', '"schema":9'), encoding="utf-8")
    with pytest.raises(PackageError, match="not a package: unknown package schema 9"):
        find_package(data, "small", AT, "s1")
