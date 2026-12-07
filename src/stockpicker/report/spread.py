"""The spread table: returns across the repeats of a picker configuration, from the
results tables alone.

`select` keeps the result rows a `--where` names, `spread` groups them by the `--by`
columns and `spread_table` shows each group's lowest, median and highest return.

- **Columns.** `--by` and `--where` take `COLUMNS`, the columns of `results` that
  name something: experiment, run, repeat, mode, instant, the three set IDs, the
  picker's ID, the model's ID and status. A null cell reads `-`.
- **Where.** `column=value` keeps the rows whose cell is the value; `a,b` keeps either.
  Each column is named once; columns together all must match.
- **Groups.** Every group also splits by `mode`, so live and replay runs never share a
  row, and by role, so baselines sit beside the pickers in their own rows. With no
  `--by`, groups are `DEFAULT_BY`.
- **A run's figure in a group** is the return of its latest priced row in the group:
  with the default grouping, its last priced value against its starting cash; grouped
  by `instant`, its return at that instant. Its repeats make the group's runs, over
  which the lowest, median (the mean of the middle two for an even number) and
  highest are taken. A group where no run was priced shows no figures.
- **Runs** counts the group's runs with a priced row; a run never priced is not counted.
- **Order.** Numbers inside a cell sort by value.
- **Tokens** are the group's rows' `tokens`, summed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from statistics import median
from typing import Any

from stockpicker.report.registry import Table
from stockpicker.report.results import ResultRow

COLUMNS = (
    "experiment",
    "run",
    "repeat",
    "mode",
    "instant",
    "universe_id",
    "price_set_id",
    "research_set_id",
    "picker_id",
    "model_id",
    "status",
)
DEFAULT_BY = ("experiment", "picker_id")
PICKER, BASELINE = "picker", "baseline"
NONE = "-"
_CENT = Decimal("0.01")


class QueryError(ValueError):
    """A `--by` or `--where` the report cannot answer."""


def cell(row: ResultRow, column: str) -> str:
    """The row's cell in a named column, as text; a null cell is `-`."""
    value = getattr(row, column)
    return NONE if value is None else str(value)


def parse_by(text: str) -> tuple[str, ...]:
    """The columns of a `--by` of comma-separated names; each once."""
    columns = tuple(name.strip() for name in text.split(","))
    for name in columns:
        _check(name)
    if len(set(columns)) != len(columns):
        raise QueryError(f"--by names a column twice: {text!r}")
    return columns


def parse_where(items: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """Each `--where` of the form `column=value[,value…]`, by column."""
    wanted: dict[str, tuple[str, ...]] = {}
    for item in items:
        column, found, values = item.partition("=")
        _check(column)
        if not found or not values:
            raise QueryError(f"--where wants column=value, got {item!r}")
        if column in wanted:
            raise QueryError(f"--where names {column} twice; give alternatives as a,b")
        wanted[column] = tuple(values.split(","))
    return wanted


def _check(column: str) -> None:
    if column not in COLUMNS:
        raise QueryError(
            f"not a column to group or select by: {column!r}; one of {', '.join(COLUMNS)}"
        )


def select(rows: Sequence[ResultRow], where: dict[str, tuple[str, ...]]) -> list[ResultRow]:
    """The rows whose cells match every `where` column."""
    return [row for row in rows if all(cell(row, c) in v for c, v in where.items())]


@dataclass(frozen=True)
class Group:
    """Result rows sharing their `--by` cells, mode and role, with each run's figure."""

    by: tuple[str, ...]
    mode: str
    baseline: bool
    runs: tuple[Decimal, ...]
    tokens: int

    @property
    def role(self) -> str:
        """`baseline` or `picker`."""
        return BASELINE if self.baseline else PICKER


def spread(rows: Sequence[ResultRow], by: Sequence[str]) -> list[Group]:
    """The rows' groups, in report order: by `experiment` first when it is grouped on,
    then pickers before baselines, then the other cells, then mode."""
    grouped: dict[tuple[tuple[str, ...], str, bool], list[ResultRow]] = {}
    for row in rows:
        key = (tuple(cell(row, column) for column in by), row.mode, row.baseline)
        grouped.setdefault(key, []).append(row)
    groups = [_group(key, found) for key, found in grouped.items()]
    first = [column == "experiment" for column in by]
    return sorted(groups, key=lambda g: _order(g, first))


def _order(group: Group, first: Sequence[bool]) -> tuple[Any, ...]:
    lead = tuple(_natural(t) for t, is_first in zip(group.by, first, strict=True) if is_first)
    rest = tuple(_natural(t) for t, is_first in zip(group.by, first, strict=True) if not is_first)
    return lead, group.baseline, rest, group.mode


def _natural(text: str) -> tuple[tuple[int, int, str], ...]:
    """A sort key that orders the numbers in a cell by value: repeat 2 before repeat 10."""
    return tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in re.split(r"(\d+)", text)
        if part
    )


def _group(key: tuple[tuple[str, ...], str, bool], rows: Sequence[ResultRow]) -> Group:
    latest: dict[str, ResultRow] = {}
    for row in rows:
        known = latest.get(row.run)
        if row.return_since_start is not None and (known is None or row.tick > known.tick):
            latest[row.run] = row
    figures = tuple(
        sorted(r.return_since_start for r in latest.values() if r.return_since_start is not None)
    )
    by, mode, baseline = key
    return Group(by, mode, baseline, figures, sum(row.tokens for row in rows))


def percent(fraction: Decimal) -> str:
    """A return as a signed percentage to the hundredth: `+1.50%`."""
    return f"{(fraction * 100).quantize(_CENT, rounding=ROUND_HALF_EVEN):+f}%"


def spread_table(
    groups: Sequence[Group], by: Sequence[str], where: dict[str, tuple[str, ...]]
) -> Table:
    """The table of groups: their `by` cells, mode (unless grouped by it) and role, then
    runs, lowest, median and highest return, and tokens."""
    own = "mode" not in by  # a `--by mode` column already shows it
    header = (
        *by,
        *(("mode",) if own else ()),
        "role",
        "runs",
        "lowest",
        "median",
        "highest",
        "tokens",
    )
    rows = tuple(_row(group, own) for group in groups)
    notes = [
        "return: each run's latest priced value in the group against its starting cash;"
        " lowest, median and highest are over the group's runs"
    ]
    if where:
        shown = ", ".join(f"{column}={','.join(values)}" for column, values in where.items())
        notes.append(f"where {shown}")
    return Table("returns", header, rows, tuple(notes), labels=len(by) + 1 + own)


def _row(group: Group, own: bool) -> tuple[str, ...]:
    figures = group.runs
    shown: tuple[str, ...] = (NONE, NONE, NONE)
    if figures:
        shown = (percent(figures[0]), percent(median(figures)), percent(figures[-1]))
    mode = (group.mode,) if own else ()
    return (*group.by, *mode, group.role, str(len(figures)), *shown, f"{group.tokens:,}")
