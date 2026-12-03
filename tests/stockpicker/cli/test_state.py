"""`sp state` against a scripted ledger in the temporary data directory."""

import io
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.state import money, render_state
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Money, PortfolioState, Symbol
from stockpicker.ledger.replay import RunState
from stockpicker.ledger.store import Ledger
from tests.stockpicker.ledger.scripted import AT, record_script


@pytest.fixture
def scripted(data_dir: Path) -> Ledger:
    return record_script(Ledger(DataDir(data_dir)))


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


@pytest.mark.usefixtures("scripted")
def test_state_after_the_last_tick() -> None:
    assert sp("state", "r1") == (
        0,
        "run r1: after tick 5 (as of 2026-12-21T21:15:00Z)\n"
        "cash: 94132.92 USD\n"
        "positions:\n"
        "  AAPL 60 at 120: 7200.00 USD\n"
        "value: 101332.92 USD\n",
    )


@pytest.mark.usefixtures("scripted")
def test_state_at_an_instant_between_ticks() -> None:
    assert sp("state", "r1", "--at", "2026-12-02T23:00:00Z") == (
        0,
        "run r1 at 2026-12-02T23:00:00Z: after tick 2 (as of 2026-12-02T21:15:00Z)\n"
        "cash: 84387.80 USD\n"
        "positions:\n"
        "  AAPL 60 at 110: 6600.00 USD\n"
        "  MSFT 50 at 190: 9500.00 USD\n"
        "value: 100487.80 USD\n",
    )


@pytest.mark.usefixtures("scripted")
def test_state_of_a_run_with_no_positions() -> None:
    status, text = sp("state", "r2", "--at", "2026-12-01T21:00:00Z")
    assert status == 0
    assert text.splitlines()[1:] == ["cash: 50000.00 USD", "positions: none", "value: 50000.00 USD"]


@pytest.mark.usefixtures("scripted")
def test_state_errors_are_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert sp("state", "nobody") == (1, "")
    assert capsys.readouterr().err == "sp state: no run 'nobody' in the ledger\n"
    assert sp("state", "r1", "--at", "2026-11-01T00:00:00Z") == (1, "")
    assert capsys.readouterr().err == "sp state: run r1 had not started by then\n"


def test_a_bad_instant_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as exited:
        sp("state", "r1", "--at", "yesterday")
    assert exited.value.code == 2


def test_an_unpriced_position_has_an_unknown_value() -> None:
    portfolio = PortfolioState(Money(Decimal("5")), {Symbol("AAPL"): Decimal("1.5")})
    state = RunState("r1", 1, AT[1], portfolio, {})
    assert render_state(state) == [
        "cash: 5.00 USD",
        "positions:",
        "  AAPL 1.5, no price yet",
        "value: unknown, no price for AAPL",
    ]


def test_money_rounds_half_to_even() -> None:
    assert money(Money(Decimal("0.125"))) == "0.12 USD"
    assert money(Money(Decimal("1E+3"), "EUR")) == "1000.00 EUR"
