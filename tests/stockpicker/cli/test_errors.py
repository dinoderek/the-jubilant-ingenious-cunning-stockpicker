import argparse
import io
from datetime import UTC, datetime
from typing import TextIO

import pytest

from stockpicker.cli.errors import instant, reporting
from stockpicker.core.records import RecordError
from stockpicker.ledger.events import LedgerError


def test_instant_parses_utc_text() -> None:
    assert instant("2026-12-03T21:15:00Z") == datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
    with pytest.raises(argparse.ArgumentTypeError, match="must end in Z"):
        instant("2026-12-03")


@pytest.mark.parametrize("error", [LedgerError("bad"), RecordError("bad"), ValueError("bad")])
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


def test_other_errors_are_not_swallowed() -> None:
    def crash(args: argparse.Namespace, out: TextIO) -> int:
        raise KeyError("boom")

    with pytest.raises(KeyError):
        reporting("thing", crash)(argparse.Namespace(), io.StringIO())
