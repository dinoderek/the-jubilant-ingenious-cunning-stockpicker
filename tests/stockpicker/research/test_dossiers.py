"""Dossiers: stored immutably, found by pointer, and served as of an instant."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.index import current_index, rebuild_index
from stockpicker.core.records import append_jsonl
from stockpicker.ledger.events import LedgerError
from stockpicker.research.dossiers import (
    MARKET,
    Researcher,
    latest,
    read_dossier,
    store_dossier,
    stored_dossiers,
)

T = datetime(2026, 12, 1, 21, 15, tzinfo=UTC)
WHO = Researcher(1, "sonnet", "medium")
SUBJECTS = [MARKET, "AAPL", "MSFT"]


def test_a_dossier_comes_back_by_its_pointer(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    rebuild_index(data)
    stored = store_dossier(data, "AAPL", T, WHO, "# AAPL\n")
    assert stored.pointer.startswith("dossiers/")
    assert stored.pointer.endswith(":1")
    assert read_dossier(data, stored.pointer) == stored
    assert stored.researcher == {"prompt_version": 1, "model": "sonnet", "effort": "medium"}
    # Filing keeps the index current, so the next reader need not rebuild it.
    before = data.index_path.stat().st_mtime_ns
    current_index(data)
    assert data.index_path.stat().st_mtime_ns == before


def test_stored_dossiers_are_listed_in_filing_order(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    assert stored_dossiers(data) == []
    later = store_dossier(data, "AAPL", T + timedelta(days=30), WHO, "b")
    first = store_dossier(data, "AAPL", T, WHO, "a")
    assert stored_dossiers(data) == [first, later]


def test_the_set_at_t_is_each_subjects_latest_dossier_created_at_or_before_t(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    old = store_dossier(data, "AAPL", T - timedelta(days=3), WHO, "old")
    at_t = store_dossier(data, "AAPL", T, WHO, "at t")
    after = store_dossier(data, "AAPL", T + timedelta(seconds=1), WHO, "after t")
    msft = store_dossier(data, "MSFT", T - timedelta(days=9), WHO, "msft")
    store_dossier(data, "KO", T, WHO, "not a subject")
    store_dossier(data, MARKET, T, Researcher(1, "haiku", "medium"), "another researcher's")
    store_dossier(data, "MSFT", T, Researcher(2, "sonnet", "medium"), "another prompt's")
    dossiers = stored_dossiers(data)
    assert latest(dossiers, SUBJECTS, WHO, T) == {"AAPL": at_t, "MSFT": msft}
    assert latest(dossiers, SUBJECTS, WHO, T - timedelta(seconds=1))["AAPL"] == old
    assert latest(dossiers, SUBJECTS, WHO, T + timedelta(hours=1))["AAPL"] == after
    assert latest(dossiers, SUBJECTS, WHO, T - timedelta(days=10)) == {}


def test_an_older_dossier_filed_later_is_not_the_latest(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    newer = store_dossier(data, "AAPL", T, WHO, "newer")
    store_dossier(data, "AAPL", T - timedelta(hours=1), WHO, "older, filed later")
    assert latest(stored_dossiers(data), SUBJECTS, WHO, T)["AAPL"] == newer


def test_of_two_dossiers_created_at_one_instant_the_later_filed_is_served(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    store_dossier(data, "AAPL", T, WHO, "first")
    second = store_dossier(data, "AAPL", T, WHO, "second")
    assert latest(stored_dossiers(data), SUBJECTS, WHO, T)["AAPL"] == second


@pytest.mark.parametrize(
    "record",
    [
        {"schema": 2, "subject": "AAPL", "created": "2026-12-01T21:15:00Z"},
        {"schema": 1, "subject": "AAPL", "created": "2026-12-01T21:15:00Z", "text": "x"},
        {"schema": 1, "subject": "AAPL", "created": "yesterday", "researcher": {}, "text": "x"},
        {"schema": 1, "subject": "AAPL", "created": "2026-12-01T21:15:00Z", "researcher": 1},
    ],
    ids=["schema", "no-researcher", "bad-time", "bad-researcher"],
)
def test_a_record_that_is_not_a_dossier_is_refused(
    tmp_path: Path, record: dict[str, object]
) -> None:
    data = DataDir(tmp_path)
    path = data.partition_path("dossiers", T)
    append_jsonl(path, {"text": "x", **record})
    with pytest.raises(LedgerError, match="not a dossier"):
        stored_dossiers(data)
    with pytest.raises(LedgerError, match="not a dossier"):
        read_dossier(data, f"dossiers/{path.name}:1")
