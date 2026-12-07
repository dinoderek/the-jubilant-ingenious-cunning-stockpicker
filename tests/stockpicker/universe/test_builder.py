from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.ids import CONTENT_ID
from stockpicker.core.records import append_jsonl
from stockpicker.core.types import Symbol, parse_symbol
from stockpicker.universe.builder import (
    MembershipBuilder,
    find_resolved,
    resolutions,
    resolve,
    universe_id,
)
from stockpicker.universe.definition import load_universe
from stockpicker.universe.membership import Member, Membership, UniverseError

REPO = Path(__file__).resolve().parents[3]
STARTER = REPO / "universes" / "starter"
MONDAY = datetime(2026, 11, 30, 13, 30, tzinfo=UTC)
TUESDAY = MONDAY + timedelta(days=1)
WEDNESDAY = TUESDAY + timedelta(days=1)


def member(symbol: str, joined: datetime, left: datetime | None = None) -> Member:
    return Member(parse_symbol(symbol), joined, left)


def builder(*members: Member, name: str = "small") -> MembershipBuilder:
    return MembershipBuilder(name, Membership(datetime(2026, 11, 1, tzinfo=UTC), members))


BASE = (member("MSFT", MONDAY - timedelta(days=7)), member("AAPL", MONDAY - timedelta(days=7)))


def sizes(data: DataDir) -> dict[str, int]:
    return {
        str(p.relative_to(data.root)): p.stat().st_size for p in data.root.rglob("*") if p.is_file()
    }


def test_a_resolution_is_saved_with_its_id_and_sorted_symbols(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    resolved = resolve(data, builder(*BASE), MONDAY)
    assert resolved.universe == "small"
    assert resolved.instant == MONDAY
    assert resolved.symbols == ("AAPL", "MSFT")
    assert resolved.id == universe_id("small", [Symbol("MSFT"), Symbol("AAPL")])
    assert CONTENT_ID.fullmatch(resolved.id)
    assert resolved.pointer.startswith("universes/")
    assert find_resolved(data, "small", MONDAY) == resolved


def test_a_repeat_returns_the_saved_record_and_writes_nothing(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    first = resolve(data, builder(*BASE), MONDAY)
    before = sizes(data)
    assert resolve(data, builder(*BASE), MONDAY) == first
    # The saved answer wins even when the membership has changed since.
    changed = builder(*BASE, member("KO", MONDAY - timedelta(days=1)))
    assert resolve(data, changed, MONDAY) == first
    assert sizes(data) == before


def test_an_unchanged_list_reuses_the_id_and_a_changed_list_gives_a_new_one(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    members = (*BASE, member("KO", WEDNESDAY))
    monday = resolve(data, builder(*members), MONDAY)
    tuesday = resolve(data, builder(*members), TUESDAY)
    wednesday = resolve(data, builder(*members), WEDNESDAY)
    assert monday.id == tuesday.id
    assert monday.pointer != tuesday.pointer
    assert wednesday.symbols == ("AAPL", "KO", "MSFT")
    assert wednesday.id != tuesday.id
    assert resolutions(data, monday.id) == (monday, tuesday)
    assert resolutions(data, wednesday.id) == (wednesday,)
    assert resolutions(data, "small-00000000") == ()


def test_each_universe_has_its_own_record_at_an_instant(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    small = resolve(data, builder(*BASE), MONDAY)
    other = resolve(data, builder(*BASE, name="other"), MONDAY)
    assert (small.universe, other.universe) == ("small", "other")
    assert small.id != other.id
    assert find_resolved(data, "other", MONDAY) == other
    assert find_resolved(data, "small", TUESDAY) is None


def test_an_instant_before_valid_from_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    with pytest.raises(UniverseError, match="before the membership's valid-from"):
        resolve(data, builder(*BASE), datetime(2026, 10, 31, tzinfo=UTC))
    assert sizes(data) == {}


def test_an_instant_with_no_members_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UniverseError, match="no members"):
        resolve(DataDir(tmp_path), builder(member("KO", TUESDAY)), MONDAY)


def test_any_builder_behind_the_interface_resolves(tmp_path: Path) -> None:
    @dataclass(frozen=True)
    class Fixed:
        name: str = "fixed"

        def members_at(self, instant: datetime) -> tuple[Symbol, ...]:
            return (Symbol("KO"),)

    assert resolve(DataDir(tmp_path), Fixed(), MONDAY).symbols == ("KO",)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"schema": 9}, "unknown resolved-universe schema"),
        ({"symbols": "AAPL"}, "symbols must be a list"),
    ],
)
def test_a_record_that_is_not_a_resolved_universe_is_an_error(
    tmp_path: Path, fields: dict[str, object], message: str
) -> None:
    data = DataDir(tmp_path)
    record = {"schema": 1, "universe": "small", "instant": "2026-11-30T13:30:00Z", "id": "x"}
    append_jsonl(data.partition_path("universes", MONDAY), record | fields)
    with pytest.raises(UniverseError, match=f"not a resolved universe: {message}"):
        find_resolved(data, "small", MONDAY)


def test_the_starter_universe_loads_and_resolves_to_its_ten_titles(tmp_path: Path) -> None:
    starter = load_universe(STARTER)
    resolved = resolve(DataDir(tmp_path), MembershipBuilder.of(starter), MONDAY)
    assert resolved.universe == "starter"
    assert sorted(resolved.symbols) == sorted(
        ["AAPL", "MSFT", "NVDA", "AMZN", "JPM", "UNH", "CVX", "WMT", "CAT", "DIS"]
    )
    # Valid from at or before the earliest instant a 30-day collection window reaches.
    assert starter.membership.valid_from <= MONDAY - starter.collection_window
