"""`sp universe show` over resolved universes in the temporary data directory."""

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import parse_symbol
from stockpicker.universe.builder import MembershipBuilder, resolve
from stockpicker.universe.membership import Member, Membership

MONDAY = datetime(2026, 11, 30, 13, 30, tzinfo=UTC)
START = datetime(2026, 11, 1, tzinfo=UTC)


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def builder(*symbols: str) -> MembershipBuilder:
    members = tuple(Member(parse_symbol(s), START, None) for s in symbols)
    return MembershipBuilder("small", Membership(START, members))


def test_a_resolved_universe_prints_its_members_and_every_instant_it_was_resolved_at(
    data_dir: Path,
) -> None:
    data = DataDir(data_dir)
    monday = resolve(data, builder("MSFT", "AAPL"), MONDAY)
    resolve(data, builder("MSFT", "AAPL"), MONDAY + timedelta(days=1))
    resolve(data, builder("MSFT", "AAPL", "KO"), MONDAY + timedelta(days=2))
    assert sp("universe", "show", monday.id) == (
        0,
        f"universe {monday.id}: small, 2 symbols\n"
        "symbols: AAPL, MSFT\n"
        "resolved at: 2026-11-30T13:30:00Z, 2026-12-01T13:30:00Z\n",
    )


def test_an_unknown_id_exits_1_naming_it(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    DataDir(data_dir).ensure()
    assert sp("universe", "show", "small-00000000") == (1, "")
    assert capsys.readouterr().err == "sp universe: no resolved universe 'small-00000000'\n"


def test_a_corrupt_record_is_reported(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = DataDir(data_dir)
    monday = resolve(data, builder("AAPL"), MONDAY)
    path = data.partition_path("universes", MONDAY)
    path.write_text(path.read_text().replace('"schema":1', '"schema":99'), encoding="utf-8")
    assert sp("universe", "show", monday.id) == (1, "")
    assert "not a resolved universe: unknown resolved-universe schema 99" in capsys.readouterr().err
