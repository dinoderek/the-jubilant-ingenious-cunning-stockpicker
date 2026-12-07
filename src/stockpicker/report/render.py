"""The report as text: per experiment, its runs and baselines, then each metric's table."""

from __future__ import annotations

from collections.abc import Sequence

from stockpicker.report.history import ExperimentHistory, RunHistory
from stockpicker.report.registry import Registered, Table

_INDENT = "  "
_GAP = "  "


def render_report(
    experiments: Sequence[ExperimentHistory], registered: Sequence[Registered]
) -> list[str]:
    """Each experiment's heading and tables, a blank line between them."""
    if not experiments:
        return ["no runs in the ledger"]
    lines: list[str] = []
    for experiment in experiments:
        if lines:
            lines.append("")
        lines += _heading(experiment)
        for metric in registered:
            table = metric.metric(experiment)
            if table is not None:
                lines += ["", *render_table(table)]
    return lines


def render_table(table: Table) -> list[str]:
    """The title, then aligned rows indented under it, then its notes."""
    grid = [table.header, *table.rows]
    widths = [max(len(row[column]) for row in grid) for column in range(len(table.header))]
    lines = [table.title]
    for row in grid:
        cells = [
            cell.ljust(width) if column < table.labels else cell.rjust(width)
            for column, (cell, width) in enumerate(zip(row, widths, strict=True))
        ]
        lines.append((_INDENT + _GAP.join(cells)).rstrip())
    return lines + [f"{_INDENT}{note}" for note in table.notes]


def _heading(experiment: ExperimentHistory) -> list[str]:
    pickers, baselines = experiment.pickers, experiment.baselines
    lines = [
        f"experiment {experiment.name}: {_count(len(pickers), 'run')}, "
        f"{_count(len(baselines), 'baseline')}"
    ]
    if pickers:
        lines.append(f"{_INDENT}runs: {_names(pickers)}")
    if baselines:
        lines.append(f"{_INDENT}baselines: {_names(baselines)}")
    return lines


def _names(runs: Sequence[RunHistory]) -> str:
    return ", ".join(_name(run) for run in runs)


def _name(run: RunHistory) -> str:
    labels = [label for label in (run.kind, "replay" if run.replay else None) if label]
    return f"{run.run} ({', '.join(labels)})" if labels else run.run


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"
