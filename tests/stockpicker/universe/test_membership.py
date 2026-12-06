from datetime import UTC, datetime
from pathlib import Path

import pytest

from stockpicker.core.tomltable import ConfigError
from stockpicker.universe.membership import MEMBERS_FILE, UniverseError, load_membership

VALID_FROM = "2026-10-01T00:00:00Z"


def utc(month: int, day: int, hour: int = 0) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def members_file(tmp_path: Path, rows: str, valid_from: str = VALID_FROM) -> Path:
    path = tmp_path / MEMBERS_FILE
    path.write_text(f'valid_from = "{valid_from}"\nmembers = [\n{rows}]\n', encoding="utf-8")
    return path


ROWS = """\
    { symbol = "AAPL", joined = "2026-10-01T00:00:00Z" },
    { symbol = "KO", joined = "2026-11-02T13:30:00Z" },
    { symbol = "IBM", joined = "2026-10-01T00:00:00Z", left = "2026-11-02T13:30:00Z" },
"""


def test_membership_respects_the_joined_and_left_boundaries(tmp_path: Path) -> None:
    membership = load_membership(members_file(tmp_path, ROWS))
    assert membership.valid_from == utc(10, 1)
    just_before = datetime(2026, 11, 2, 13, 29, 59, tzinfo=UTC)
    assert membership.members_at(just_before) == ("AAPL", "IBM")
    assert membership.members_at(utc(11, 2, 13).replace(minute=30)) == ("AAPL", "KO")
    assert membership.members_at(utc(10, 1)) == ("AAPL", "IBM")


def test_an_instant_before_valid_from_is_refused(tmp_path: Path) -> None:
    membership = load_membership(members_file(tmp_path, ROWS))
    with pytest.raises(UniverseError, match="before the membership's valid-from"):
        membership.members_at(datetime(2026, 9, 30, 23, 59, 59, tzinfo=UTC))


def test_an_instant_must_be_utc(tmp_path: Path) -> None:
    membership = load_membership(members_file(tmp_path, ROWS))
    with pytest.raises(ValueError, match="UTC"):
        membership.members_at(datetime(2026, 11, 2))


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ('    { symbol = "aapl", joined = "2026-10-01T00:00:00Z" },\n', r"members\[0\]\.symbol"),
        ('    { symbol = "AAPL" },\n', r"members\[0\]\.joined: missing"),
        ('    { symbol = "AAPL", joined = "2026-09-01T00:00:00Z" },\n', "before valid_from"),
        (
            '    { symbol = "AAPL", joined = "2026-10-02T00:00:00Z",'
            ' left = "2026-10-02T00:00:00Z" },\n',
            r"members\[0\]\.left: must be after joined",
        ),
        ('    { symbol = "AAPL", joined = "2026-10-01T00:00:00Z", sector = "x" },\n', "sector"),
        (ROWS + '    { symbol = "KO", joined = "2026-10-01T00:00:00Z" },\n', "more than one row"),
    ],
)
def test_a_bad_row_is_a_config_error_naming_the_key(
    tmp_path: Path, rows: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_membership(members_file(tmp_path, rows))


def test_a_missing_unreadable_or_unknown_top_level_key_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing"):
        load_membership(tmp_path / MEMBERS_FILE)
    path = tmp_path / MEMBERS_FILE
    path.write_text("valid_from = \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_membership(path)
    path.write_text(f'valid_from = "{VALID_FROM}"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="members: missing"):
        load_membership(path)
    members_file(tmp_path, ROWS)
    path.write_text(path.read_text(encoding="utf-8") + 'note = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="note: unknown key"):
        load_membership(path)
