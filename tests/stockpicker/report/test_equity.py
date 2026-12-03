"""The equity metric: each run's equity side by side, and its return."""

from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Money
from stockpicker.ledger.events import run_event
from stockpicker.ledger.store import Ledger
from stockpicker.report.equity import equity, run_return
from stockpicker.report.history import ExperimentHistory, RunHistory, equity_series, load_histories
from tests.stockpicker.report.scripted import PICKER, START, record_script, valuation


@pytest.fixture
def mvp(data_dir: Path) -> ExperimentHistory:
    ledger = record_script(Ledger(DataDir(data_dir)))
    return next(history for history in load_histories(ledger) if history.name == "mvp")


def test_the_table_has_a_column_per_run_and_a_row_per_valuation(mvp: ExperimentHistory) -> None:
    table = equity(mvp)
    assert table.title == "equity (USD)"
    assert table.header == ("as of", PICKER, "mvp.equal-weight", "mvp.index")
    assert table.rows == (
        ("2026-12-01T21:00:00Z", "100000.00", "100000.00", "100000.00"),
        ("2026-12-01T21:15:00Z", "100000.00", "100000.00", "100000.00"),
        ("2026-12-02T21:15:00Z", "101000.50", "", "99500.00"),
        ("2026-12-03T21:15:00Z", "unpriced", "102345.68", "99000.00"),
        ("return", "+1.00%", "+2.35%", "-1.00%"),
    )


def test_the_return_is_the_last_priced_total_against_the_starting_cash(
    mvp: ExperimentHistory,
) -> None:
    picker = mvp.runs[0]
    assert run_return(picker, equity_series(picker)) == Decimal("0.010005")


def test_mixed_currencies_are_shown_per_cell() -> None:
    euro = run_event("eu", START, Money(Decimal("10"), "EUR"), experiment="x")
    dollar = run_event("us", START, Money(Decimal("10")), experiment="x")
    experiment = ExperimentHistory(
        "x", (RunHistory("eu", (euro,)), RunHistory("us", (dollar, valuation("us", 1, "12"))))
    )
    table = equity(experiment)
    assert table.title == "equity"
    assert table.rows == (
        ("2026-12-01T21:00:00Z", "10.00 EUR", "10.00 USD"),
        ("2026-12-01T21:15:00Z", "", "12.00 USD"),
        ("return", "+0.00%", "+20.00%"),
    )


def test_a_run_with_no_starting_cash_has_no_return() -> None:
    start = run_event("zero", START, Money(Decimal("0")), experiment="x")
    run = RunHistory("zero", (start,))
    assert run_return(run, equity_series(run)) == 0
