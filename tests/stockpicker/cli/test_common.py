import argparse
import io
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import pytest

from stockpicker.cli import common, main
from stockpicker.cli.common import CommandError, instant, reporting
from stockpicker.core.records import RecordError
from stockpicker.ledger.events import LedgerError


def test_instant_parses_utc_text() -> None:
    assert instant("2026-12-03T21:15:00Z") == datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
    with pytest.raises(argparse.ArgumentTypeError, match="must end in Z"):
        instant("2026-12-03")


@pytest.mark.parametrize("error", [CommandError("bad"), LedgerError("bad"), RecordError("bad")])
def test_expected_errors_become_a_message_and_status_1(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(args: argparse.Namespace, out: TextIO) -> int:
        raise error

    assert reporting("thing", fail)(argparse.Namespace(), io.StringIO()) == 1
    assert capsys.readouterr().err == "sp thing: bad\n"


def test_success_passes_through() -> None:
    def ok(args: argparse.Namespace, out: TextIO) -> int:
        out.write("done\n")
        return 0

    out = io.StringIO()
    assert reporting("thing", ok)(argparse.Namespace(), out) == 0
    assert out.getvalue() == "done\n"


@pytest.mark.parametrize("error", [ValueError("bug"), KeyError("bug")])
def test_other_errors_keep_their_traceback(error: Exception) -> None:
    def crash(args: argparse.Namespace, out: TextIO) -> int:
        raise error

    with pytest.raises(type(error)):
        reporting("thing", crash)(argparse.Namespace(), io.StringIO())


def test_data_dir_follows_the_environment(data_dir: Path) -> None:
    assert common.data_dir().root == data_dir


def test_a_relative_data_dir_is_a_command_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STOCKPICKER_DATA", "relative/data")
    with pytest.raises(CommandError, match="must be an absolute path"):
        common.data_dir()
    assert main(["state", "r1"], out=io.StringIO()) == 1
    assert "sp state: $STOCKPICKER_DATA must be an absolute path" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["state", "r1"], ["tick", "show", "r1", "1"]])
def test_reading_commands_refuse_a_missing_data_dir(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "typo"
    monkeypatch.setenv("STOCKPICKER_DATA", str(missing))
    assert main(argv, out=io.StringIO()) == 1
    assert f"no data directory at {missing}" in capsys.readouterr().err
    assert not missing.exists()
    assert common.data_dir().root == missing  # creating is the caller's business
