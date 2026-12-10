"""Equity series and token totals, computed from a scripted ledger."""

from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import format_instant
from stockpicker.ledger.events import PACKAGE, SESSION, Event, LedgerError
from stockpicker.ledger.store import Ledger
from stockpicker.report.history import (
    UNNAMED,
    ExperimentHistory,
    Point,
    RunHistory,
    TokenUse,
    equity_series,
    load_histories,
    picker_tokens,
)
from tests.stockpicker.report.scripted import (
    AT,
    EQUAL,
    INDEX,
    PICKER,
    START,
    record_script,
    script,
    usd,
)


@pytest.fixture
def histories(data_dir: Path) -> dict[str, ExperimentHistory]:
    ledger = record_script(Ledger(DataDir(data_dir)))
    return {history.name: history for history in load_histories(ledger)}


def runs(history: ExperimentHistory) -> dict[str, RunHistory]:
    return {run.run: run for run in history.runs}


def test_runs_are_grouped_by_experiment_pickers_before_baselines(
    histories: dict[str, ExperimentHistory],
) -> None:
    assert list(histories) == [UNNAMED, "mvp", "other"]
    mvp = histories["mvp"]
    assert [run.run for run in mvp.runs] == [PICKER, EQUAL, INDEX]
    assert [run.run for run in mvp.pickers] == [PICKER]
    assert [(run.run, run.kind) for run in mvp.baselines] == [
        (EQUAL, "equal-weight"),
        (INDEX, "buy-and-hold-index"),
    ]
    loose = histories[UNNAMED].runs[0]
    assert (loose.run, loose.kind, loose.baseline) == ("loose", None, False)


def test_equity_series(histories: dict[str, ExperimentHistory]) -> None:
    mvp = runs(histories["mvp"])
    assert equity_series(mvp[PICKER]) == [
        Point(START, usd("100000")),
        Point(AT[1], usd("100000")),
        Point(AT[2], usd("101000.50")),
        Point(AT[3], None),
    ]
    assert [p.at for p in equity_series(mvp[EQUAL])] == [START, AT[1], AT[3]]
    assert equity_series(mvp[INDEX])[-1] == Point(AT[3], usd("99000.004"))


def test_picker_tokens_per_tick(histories: dict[str, ExperimentHistory]) -> None:
    mvp = runs(histories["mvp"])
    assert picker_tokens(mvp[PICKER]) == {
        AT[1]: TokenUse(1, 100, 20, 300, 1000),
        AT[2]: TokenUse(2, 200, 40, 0, 2000),
        AT[3]: TokenUse(1, 10, 5, 0, 0),
    }
    assert picker_tokens(mvp[INDEX]) == {}


def test_token_use_adds_up() -> None:
    assert TokenUse(1, 2, 3, 4, 5) + TokenUse(10, 20, 30, 40, 50) == TokenUse(11, 22, 33, 44, 55)


def test_token_use_totals_every_count_but_the_sessions() -> None:
    assert TokenUse(7, 2, 3, 4, 5).total == 14


def test_explicit_null_token_counts_are_distinct_from_zero() -> None:
    first = TokenUse.read({"input": None, "output": 2, "cache_creation": None, "cache_read": 0}, 1)
    assert first == TokenUse(1, None, 2, None, 0)
    assert first.total == 2
    observed = first + TokenUse(1, 3, None, None, None)
    assert observed == TokenUse(2, 3, 2, None, 0)
    assert observed.total == 5


@pytest.mark.parametrize(
    "used",
    [None, {"input": 1}, {"input": -1, "output": 0, "cache_creation": 0, "cache_read": 0}],
    ids=["missing", "incomplete", "negative"],
)
def test_bad_token_counts_are_a_ledger_error(used: object) -> None:
    with pytest.raises(LedgerError, match="token"):
        TokenUse.read(used, 1)


def test_a_bad_session_count_is_a_ledger_error() -> None:
    start = script()[0]
    data = {"attempts": True, "tokens": {"input": 0}}
    run = RunHistory(start.run, (start, Event(start.run, 1, SESSION, SESSION, AT[1], data)))
    with pytest.raises(LedgerError, match="session count"):
        picker_tokens(run)


def test_a_history_begins_with_its_run_event() -> None:
    with pytest.raises(LedgerError, match="begin with its run event"):
        RunHistory("r1", ())


def test_an_experiments_research_is_what_was_filed_for_the_packages_its_runs_were_served(
    data_dir: Path,
) -> None:
    ledger = record_script(Ledger(DataDir(data_dir)))
    # `mvp`'s picker run is served at ticks 1 and 2; `other`'s run at tick 1, another
    # universe; `loose` never.
    for run, tick, universe in (
        (PICKER, 1, "u-1"),
        (PICKER, 2, "u-1"),
        ("other.picker.1", 1, "u-2"),
    ):
        served = {"package": "p", "universe": universe}
        ledger.record(Event(run, tick, PACKAGE, PACKAGE, AT[tick], served))
    filed = [
        {"universe_id": universe, "instant": format_instant(AT[tick]), "subject": subject}
        for universe, tick, subject in (
            ("u-1", 2, "second"),
            ("u-1", 1, "first"),
            ("u-1", 3, "never served"),
            ("u-2", 1, "other's"),
            ("u-2", 2, "never served"),
        )
    ]
    found = {
        history.name: [output["subject"] for output in history.research]
        for history in load_histories(ledger, filed)
    }
    assert found == {UNNAMED: [], "mvp": ["first", "second"], "other": ["other's"]}
    assert all(history.research == () for history in load_histories(ledger))
