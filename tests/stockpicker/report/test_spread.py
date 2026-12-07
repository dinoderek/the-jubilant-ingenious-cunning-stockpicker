"""The spread table: grouping, filtering and the lowest, median and highest return."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.store import Ledger
from stockpicker.report.results import ResultRow, result_rows, results_index
from stockpicker.report.spread import (
    COLUMNS,
    DEFAULT_BY,
    QueryError,
    cell,
    parse_by,
    parse_where,
    percent,
    select,
    spread,
    spread_table,
)
from tests.stockpicker.report.scripted_results import INDEX, PICKER, record_script


@pytest.fixture
def rows(data_dir: Path) -> list[ResultRow]:
    data = DataDir(data_dir)
    record_script(Ledger(data), data)
    with results_index(data) as connection:
        return result_rows(connection)


def shown(
    rows: list[ResultRow], by: tuple[str, ...], where: dict[str, tuple[str, ...]]
) -> list[list[str]]:
    chosen = select(rows, where)
    return [list(row) for row in spread_table(spread(chosen, by), by, where).rows]


def test_the_default_groups_show_the_spread_across_repeats_beside_the_baseline(
    rows: list[ResultRow],
) -> None:
    table = spread_table(spread(rows, DEFAULT_BY), DEFAULT_BY, {})
    assert table.header == (
        "experiment",
        "picker_id",
        "mode",
        "role",
        "runs",
        "lowest",
        "median",
        "highest",
        "tokens",
    )
    assert table.rows == (
        ("exp", PICKER, "live", "picker", "3", "-2.00%", "+0.50%", "+2.00%", "7,805"),
        ("exp", PICKER, "replay", "picker", "1", "+0.30%", "+0.30%", "+0.30%", "3,345"),
        ("exp", INDEX, "live", "baseline", "1", "+0.40%", "+0.40%", "+0.40%", "0"),
    )
    assert table.labels == 4


def test_replay_runs_never_share_a_row_with_live_runs(rows: list[ResultRow]) -> None:
    modes = [(group.mode, len(group.runs)) for group in spread(rows, ("picker_id",))]
    assert modes == [("live", 3), ("replay", 1), ("live", 1)]


def test_the_median_of_an_even_number_of_runs_is_the_mean_of_the_middle_two(
    rows: list[ResultRow],
) -> None:
    live = select(rows, {"mode": ("live",), "picker_id": (PICKER,), "repeat": ("1", "2")})
    (group,) = spread(live, ("picker_id",))
    assert [percent(group_run) for group_run in group.runs] == ["-2.00%", "+2.00%"]
    assert shown(live, ("picker_id",), {})[0][5] == "+0.00%"


def test_where_keeps_the_rows_whose_cells_match_every_column(rows: list[ResultRow]) -> None:
    assert len(select(rows, {})) == 15
    assert {r.run for r in select(rows, {"repeat": ("1",)})} == {"lean-r1", "index-r1", "replay-r1"}
    both = select(rows, {"repeat": ("1", "2"), "mode": ("live",), "status": ("failed",)})
    assert [(r.run, r.tick) for r in both] == [("lean-r2", 2)]
    assert [r.run for r in select(rows, {"picker_id": (INDEX,), "instant": ("nope",)})] == []


def test_every_named_column_can_select_and_group(rows: list[ResultRow]) -> None:
    for column in COLUMNS:
        value = cell(rows[0], column)
        kept = select(rows, {column: (value,)})
        assert kept
        assert all(cell(r, column) == value for r in kept)
        assert spread(rows, (column,))


def test_a_null_cell_reads_as_a_dash_and_can_be_selected(rows: list[ResultRow]) -> None:
    no_model = select(rows, {"model_id": ("-",)})
    assert {r.run for r in no_model} == {"index-r1", "lean-r3"}
    assert cell(no_model[0], "model_id") == "-"


def test_grouping_by_instant_shows_the_spread_at_each_instant(rows: list[ResultRow]) -> None:
    table = shown(rows, ("instant",), {"picker_id": (PICKER,), "mode": ("live",)})
    assert table == [
        ["2026-12-02T13:00:00Z", "live", "picker", "3", "+0.00%", "+0.00%", "+0.00%", "2,230"],
        ["2026-12-03T13:00:00Z", "live", "picker", "3", "-1.00%", "+0.50%", "+1.00%", "3,345"],
        ["2026-12-04T13:00:00Z", "live", "picker", "2", "-2.00%", "+0.00%", "+2.00%", "2,230"],
    ]


def test_grouping_by_repeat_gives_each_repeat_its_own_figure(rows: list[ResultRow]) -> None:
    table = shown(rows, ("repeat",), {"picker_id": (PICKER,), "mode": ("live",)})
    assert [(row[0], row[3], row[5]) for row in table] == [
        ("1", "1", "+2.00%"),
        ("2", "1", "-2.00%"),
        ("3", "1", "+0.50%"),
    ]


def test_a_group_with_nothing_priced_shows_no_figures(rows: list[ResultRow]) -> None:
    skipped = [r for r in rows if r.value is None]
    assert shown(skipped, ("run",), {}) == [["lean-r3", "live", "picker", "0", "-", "-", "-", "0"]]


def test_a_zero_return_counts_as_a_figure(rows: list[ResultRow]) -> None:
    row = replace(
        next(iter(rows)), value=Decimal(5), return_since_start=Decimal(0), run="zero", tick=9
    )
    (group,) = spread([row], ("run",))
    assert group.runs == (Decimal(0),)


def test_the_note_names_the_filter(rows: list[ResultRow]) -> None:
    where = {"repeat": ("1", "2"), "mode": ("live",)}
    notes = spread_table(spread(select(rows, where), DEFAULT_BY), DEFAULT_BY, where).notes
    assert len(notes) == 2
    assert notes[1] == "where repeat=1,2, mode=live"


def test_columns_are_parsed_and_checked() -> None:
    assert parse_by("universe_id, repeat") == ("universe_id", "repeat")
    assert parse_where(["repeat=1,2", "mode=replay"]) == {"repeat": ("1", "2"), "mode": ("replay",)}
    for text in ("nope", "repeat,repeat", "repeat,"):
        with pytest.raises(QueryError):
            parse_by(text)
    for item in ("repeat", "repeat=", "nope=1"):
        with pytest.raises(QueryError):
            parse_where([item])
    with pytest.raises(QueryError, match="twice"):
        parse_where(["repeat=1", "repeat=2"])


def test_a_return_is_a_signed_percentage_to_the_hundredth() -> None:
    assert [percent(Decimal(x)) for x in ("0.015", "-0.0005", "0", "0.123456")] == [
        "+1.50%",
        "-0.05%",
        "+0.00%",
        "+12.35%",
    ]


def test_numbers_in_a_cell_sort_by_value(rows: list[ResultRow]) -> None:
    many = [replace(r, run=f"r{n}", repeat=n) for n in (10, 2, 1) for r in rows[:1]]
    assert [g.by for g in spread(many, ("repeat",))] == [("1",), ("2",), ("10",)]
