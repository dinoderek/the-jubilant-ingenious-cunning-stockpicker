"""`sp report [<experiment>...] [--by <column>,…] [--where <column>=<value>…]`: each run's
return against the baselines.

It reads the data directory alone (`stockpicker.report`), never a market-data source or
a model. The spread table (`stockpicker.report.spread`) comes from the results tables
and covers the rows `--where` keeps, grouped by `--by`. With neither, the report also
shows each experiment's detail tables, one per registered metric, from its runs' events
and the research outputs behind the packages they were served; named experiments limit
both.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import Any, TextIO

from stockpicker.cli.command import Command
from stockpicker.cli.common import CommandError, data_dir, reporting
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.filed import RESEARCH, every_filed
from stockpicker.ledger.store import Ledger
from stockpicker.report.history import ExperimentHistory, load_histories
from stockpicker.report.registry import metrics
from stockpicker.report.render import render_report, render_table
from stockpicker.report.results import result_rows, results_index
from stockpicker.report.spread import (
    COLUMNS,
    DEFAULT_BY,
    QueryError,
    parse_by,
    parse_where,
    select,
    spread,
    spread_table,
)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("experiment", nargs="*", help="only these experiments (default: all)")
    parser.add_argument(
        "--by",
        metavar="COLUMNS",
        help=f"group by these comma-separated columns (default {','.join(DEFAULT_BY)}); "
        f"columns: {', '.join(COLUMNS)}",
    )
    parser.add_argument(
        "--where",
        action="append",
        default=[],
        metavar="COLUMN=VALUE",
        help="keep rows whose column is the value (a,b for either); repeat for more columns",
    )


def _experiments(args: argparse.Namespace, histories: list[ExperimentHistory]) -> list[str]:
    have = {history.name for history in histories}
    unknown = [name for name in args.experiment if name not in have]
    if unknown:
        raise CommandError(f"no runs of experiment {unknown[0]!r} in the ledger")
    return list(args.experiment)


def _research(data: DataDir, detailed: bool) -> list[Mapping[str, Any]]:
    """Every filed research output, for the detail tables; none when they are not shown."""
    return [found.record for found in every_filed(data, RESEARCH)] if detailed else []


def _run(args: argparse.Namespace, out: TextIO) -> int:
    data = data_dir(existing=True)
    detailed = not args.by and not args.where
    histories = load_histories(Ledger(data), _research(data, detailed))
    named = _experiments(args, histories)
    try:
        by = parse_by(args.by) if args.by else DEFAULT_BY
        where = parse_where(args.where)
        if named and "experiment" in where:
            raise QueryError("name experiments or --where experiment=…, not both")
        if named:
            where["experiment"] = tuple(named)
    except QueryError as error:
        raise CommandError(str(error)) from error
    if not histories:
        out.write("no runs in the ledger\n")
        return 0
    lines = _spread(data, by, where)
    if detailed:
        details = [h for h in histories if not named or h.name in named]
        lines += ["", *render_report(details, metrics())]
    out.write("".join(f"{line}\n" for line in lines))
    return 0


def _spread(data: DataDir, by: tuple[str, ...], where: dict[str, tuple[str, ...]]) -> list[str]:
    with results_index(data) as connection:
        rows = select(result_rows(connection), where)
    if not rows:
        return ["no results" if not where else "no results match"]
    return render_table(spread_table(spread(rows, by), by, where))


REPORT = Command(
    "report",
    "show each run's return against the baselines, its equity, token use and research",
    _arguments,
    reporting("report", _run),
)
