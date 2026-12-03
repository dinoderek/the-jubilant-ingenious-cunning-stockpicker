"""The `equity` metric: every run's equity at each instant it was valued, side by side.

One row per instant any run of the experiment was valued at, or started at; one
column per run, picker runs then baselines. A cell is the run's total rounded
to the cent, `unpriced` while a holding had no price, and blank when the run
was not valued then (a skipped tick, or before it started). The last row is
each run's return: its last priced total against its starting cash.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

from stockpicker.core.timeutil import format_instant
from stockpicker.core.types import Money
from stockpicker.report.history import ExperimentHistory, Point, RunHistory, equity_series
from stockpicker.report.registry import Table, register

UNPRICED = "unpriced"
_CENT = Decimal("0.01")


@register("equity", order=10)
def equity(experiment: ExperimentHistory) -> Table:
    """The experiment's equity table."""
    series = {run.run: equity_series(run) for run in experiment.runs}
    currencies = {run.starting_cash.currency for run in experiment.runs}
    shown = currencies.pop() if len(currencies) == 1 else None
    instants = sorted({point.at for points in series.values() for point in points})
    by_instant = {run: {p.at: p for p in points} for run, points in series.items()}
    rows = [
        (
            format_instant(at),
            *(_cell(by_instant[run.run].get(at), shown) for run in experiment.runs),
        )
        for at in instants
    ]
    returns = ("return", *(_return(run, series[run.run]) for run in experiment.runs))
    title = "equity" if shown is None else f"equity ({shown})"
    return Table(title, ("as of", *(run.run for run in experiment.runs)), (*rows, returns))


def run_return(run: RunHistory, points: list[Point]) -> Decimal:
    """The run's last priced total against its starting cash, as a fraction."""
    start = run.starting_cash
    last = next(point.total for point in reversed(points) if point.total is not None)
    return (last - start).amount / start.amount if start.amount else Decimal(0)


def _return(run: RunHistory, points: list[Point]) -> str:
    percent = (run_return(run, points) * 100).quantize(_CENT, rounding=ROUND_HALF_EVEN)
    return f"{percent:+f}%"


def _cell(point: Point | None, shown: str | None) -> str:
    if point is None:
        return ""
    if point.total is None:
        return UNPRICED
    return _money(point.total, shown)


def _money(total: Money, shown: str | None) -> str:
    amount = f"{total.amount.quantize(_CENT, rounding=ROUND_HALF_EVEN):f}"
    return amount if total.currency == shown else f"{amount} {total.currency}"
