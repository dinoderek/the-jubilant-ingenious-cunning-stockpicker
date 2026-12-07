"""The results tables: one row per run and tick, the entity tables, and their rebuilds."""

from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.records import append_jsonl
from stockpicker.ledger.events import Event, LedgerError, run_event
from stockpicker.ledger.store import Ledger
from stockpicker.report import results
from stockpicker.report.results import ResultRow, ResultsError, result_rows, results_index
from tests.stockpicker.report.scripted import usd
from tests.stockpicker.report.scripted_results import (
    AT,
    INDEX,
    MODEL,
    PICKER,
    START,
    UNIVERSE,
    record_script,
)

TOKENS = 1115


@pytest.fixture
def data(data_dir: Path) -> DataDir:
    store = DataDir(data_dir)
    record_script(Ledger(store), store)
    return store


def rows(data: DataDir) -> dict[tuple[str, int], ResultRow]:
    with results_index(data) as connection:
        return {(row.run, row.tick): row for row in result_rows(connection)}


def table(data: DataDir, sql: str) -> list[tuple[object, ...]]:
    with results_index(data) as connection:
        return connection.execute(sql).fetchall()


def test_a_run_and_tick_have_one_row_with_every_column(data: DataDir) -> None:
    found = rows(data)
    assert len(found) == 15
    assert found[("lean-r1", 2)] == ResultRow(
        experiment="exp",
        run="lean-r1",
        repeat=1,
        mode="live",
        tick=2,
        instant="2026-12-03T13:00:00Z",
        universe_id=UNIVERSE,
        price_set_id="ps-2",
        research_set_id="rs-2",
        picker_id=PICKER,
        model_id=MODEL,
        currency="USD",
        value=Decimal("101000"),
        return_since_start=Decimal("0.01"),
        tokens=TOKENS,
        status="decided",
        baseline=False,
    )
    assert found[("lean-r2", 3)].return_since_start == Decimal("-0.02")
    assert {row.instant for row in found.values()} == {
        "2026-12-02T13:00:00Z",
        "2026-12-03T13:00:00Z",
        "2026-12-04T13:00:00Z",
    }


def test_a_baseline_runs_no_model_and_a_replay_run_is_marked(data: DataDir) -> None:
    found = rows(data)
    baseline = found[("index-r1", 3)]
    assert (baseline.picker_id, baseline.model_id, baseline.tokens) == (INDEX, None, 0)
    assert baseline.baseline
    assert not found[("lean-r1", 1)].baseline
    assert {row.mode for row in found.values() if row.run == "replay-r1"} == {"replay"}
    assert {row.mode for row in found.values() if row.run != "replay-r1"} == {"live"}


def test_a_tick_is_decided_held_or_failed(data: DataDir) -> None:
    found = rows(data)
    assert [found[("lean-r2", tick)].status for tick in (1, 2, 3)] == [
        "decided",
        "failed",
        "held",
    ]
    assert [found[("lean-r3", tick)].status for tick in (1, 2, 3)] == ["held", "decided", "held"]


def test_a_skipped_tick_has_a_row_with_no_ids_or_value(data: DataDir) -> None:
    skipped = rows(data)[("lean-r3", 3)]
    assert (skipped.universe_id, skipped.price_set_id, skipped.research_set_id) == (None,) * 3
    assert (skipped.value, skipped.return_since_start, skipped.tokens) == (None, None, 0)
    assert (skipped.picker_id, skipped.status) == (PICKER, "held")


def test_a_tick_not_yet_decided_and_a_runs_start_have_no_row(data: DataDir) -> None:
    ledger = Ledger(data)
    ledger.record(run_event("wait-r1", START, usd("10"), picker="x-00000000"))
    ledger.record(Event("wait-r1", 1, "tick", "tick", AT[1], {"skipped": False}))
    ledger.record(Event("wait-r1", 1, "package", "package", AT[1], {"universe": UNIVERSE}))
    found = rows(data)
    assert not [key for key in found if key[0] == "wait-r1"]
    assert all(tick >= 1 for _, tick in found)


def test_a_run_event_without_the_pipeline_s_fields_gets_defaults(data_dir: Path) -> None:
    store = DataDir(data_dir)
    ledger = Ledger(store)
    ledger.record(run_event("bare", START, usd("10")))
    ledger.record(Event("bare", 1, "tick", "tick", AT[1], {"next_due": "x", "skipped": True}))
    (row,) = rows(store).values()
    assert (row.experiment, row.picker_id, row.repeat, row.mode) == (
        "(no experiment)",
        "bare",
        1,
        "live",
    )
    assert table(store, "SELECT id, name, kind, baseline, settings FROM pickers") == [
        ("bare", "bare", "", 0, "{}")
    ]


@pytest.mark.parametrize("name", ["repeat", "replay", "settings", "picker"])
def test_a_run_event_field_of_the_wrong_type_is_refused(data_dir: Path, name: str) -> None:
    store = DataDir(data_dir)
    Ledger(store).record(run_event("bad", START, usd("10"), **{name: 3.5}))
    with pytest.raises(ResultsError, match=f"`{name}` is not usable"), results_index(store):
        pass
    assert issubclass(ResultsError, LedgerError)


def test_the_entity_tables_list_each_id_with_its_name_and_settings(data: DataDir) -> None:
    assert table(data, "SELECT * FROM universes") == [(UNIVERSE, "u", "AAPL MSFT", 2)]
    assert table(data, "SELECT id, universe_id, symbols, missing FROM price_sets") == [
        ("ps-1", UNIVERSE, "AAPL MSFT", ""),
        ("ps-2", UNIVERSE, "AAPL MSFT", ""),
        ("ps-3", UNIVERSE, "AAPL MSFT", "MSFT"),
    ]
    assert table(data, "SELECT id, name, kind, baseline FROM pickers ORDER BY id") == [
        (INDEX, "index", "buy-and-hold-index", 1),
        (PICKER, "lean", "claude", 0),
    ]
    (settings,) = table(data, f"SELECT settings, portfolio FROM pickers WHERE id = '{PICKER}'")
    assert settings == (
        '{"effort":"medium","model":"sonnet","prompt":"0f0f0f0f"}',
        '{"currency":"USD","starting_cash":"100000"}',
    )


def test_a_research_set_counts_its_rejected_outputs_gaps_drops_and_tokens(data: DataDir) -> None:
    found = table(
        data,
        "SELECT id, settings, withheld, gaps, rejected, dropped, tokens"
        " FROM research_sets ORDER BY id",
    )
    spent = 2 * (TOKENS + TOKENS - 5)
    assert found == [
        ("rs-1", "digest", "MSFT", 0, 0, 1, spent),
        ("rs-2", "digest", "", 2, 1, 2, spent),
        ("rs-3", "digest", "", 0, 0, 3, spent),
    ]


def test_rebuilding_twice_gives_the_same_rows(data: DataDir) -> None:
    first = table(data, "SELECT * FROM results ORDER BY run, tick")
    with results_index(data) as connection:
        results._rebuild(connection)
    assert table(data, "SELECT * FROM results ORDER BY run, tick") == first
    DataDir(data.root).index_path.unlink()
    assert table(data, "SELECT * FROM results ORDER BY run, tick") == first


def test_an_index_that_matches_the_files_is_not_rebuilt(data: DataDir) -> None:
    with results_index(data) as connection:
        connection.execute("UPDATE results SET status = 'marked' WHERE run = 'index-r1'")
        connection.commit()
    assert {row.status for key, row in rows(data).items() if key[0] == "index-r1"} == {"marked"}


def test_new_records_make_the_tables_stale_and_a_read_rebuilds_them(data: DataDir) -> None:
    assert len(rows(data)) == 15
    Ledger(data).record(run_event("extra-r1", START, usd("10"), picker="x-00000000"))
    Ledger(data).record(Event("extra-r1", 1, "tick", "tick", AT[1], {"skipped": True}))
    assert ("extra-r1", 1) in rows(data)
    assert len(rows(data)) == 16


def test_a_schema_version_change_rebuilds_the_tables(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    with results_index(data) as connection:
        connection.execute("UPDATE results SET status = 'marked'")
        connection.commit()
    assert {row.status for row in rows(data).values()} == {"marked"}
    monkeypatch.setattr(results, "SCHEMA_VERSION", results.SCHEMA_VERSION + 1)
    assert "marked" not in {row.status for row in rows(data).values()}
    with results_index(data) as connection:
        stored = connection.execute("SELECT schema_version FROM results_meta").fetchall()
    assert stored == [(results.SCHEMA_VERSION,)]


def test_a_filed_record_the_tables_cannot_read_is_refused(data_dir: Path) -> None:
    store = DataDir(data_dir).ensure()
    Ledger(store).record(run_event("r", START, usd("10")))
    path = store.partition_path("researchsets", AT[1])
    append_jsonl(path, {"id": "rs-x"})
    with pytest.raises(ResultsError, match="filed record"), results_index(store):
        pass


def test_an_empty_data_directory_has_no_rows(data_dir: Path) -> None:
    store = DataDir(data_dir).ensure()
    assert rows(store) == {}
    with results_index(store) as connection:
        tables = {n for (n,) in connection.execute("SELECT name FROM sqlite_master")}
    assert {"results", "universes", "price_sets", "research_sets", "pickers"} <= tables
