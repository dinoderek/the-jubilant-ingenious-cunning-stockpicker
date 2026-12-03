"""Equity series and token totals, computed from a scripted ledger."""

from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import SESSION, Event, LedgerError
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
    research_tokens,
)
from tests.stockpicker.report.scripted import (
    AT,
    EQUAL,
    INDEX,
    PICKER,
    START,
    record_script,
    research_set,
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


def test_research_tokens_count_a_shared_set_once(
    histories: dict[str, ExperimentHistory],
) -> None:
    assert research_tokens(histories["mvp"]) == {AT[1]: TokenUse(3, 110, 1100, 10, 5)}
    assert research_tokens(histories["other"]) == {}


def test_token_use_adds_up() -> None:
    assert TokenUse(1, 2, 3, 4, 5) + TokenUse(10, 20, 30, 40, 50) == TokenUse(11, 22, 33, 44, 55)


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


def test_refreshes_must_be_a_list_of_objects() -> None:
    start = script()[0]
    bad = research_set(start.run, 1, ["not an object"])
    experiment = ExperimentHistory("mvp", (RunHistory(start.run, (start, bad)),))
    with pytest.raises(LedgerError, match="list of objects"):
        research_tokens(experiment)


def test_a_history_begins_with_its_run_event() -> None:
    with pytest.raises(LedgerError, match="begin with its run event"):
        RunHistory("r1", ())
