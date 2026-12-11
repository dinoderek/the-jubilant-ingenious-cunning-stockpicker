"""The `tokens` metric: model sessions and tokens per tick, by picker run.

One row per tick and picker run with a `session` event at that tick, then one
total row per run. Baselines run no picker sessions, so they have no rows of their
own; an experiment with no picker sessions has no table.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from stockpicker.core.timeutil import format_instant
from stockpicker.report.history import ExperimentHistory, TokenUse, picker_tokens
from stockpicker.report.registry import Table, register

HEADER = ("as of", "by", "sessions", "input", "output", "cache write", "cache read")


@register("tokens", order=20)
def tokens(experiment: ExperimentHistory) -> Table | None:
    """The experiment's token table, or None if it ran no model sessions."""
    users: dict[str, dict[datetime, TokenUse]] = {
        run.run: picker_tokens(run) for run in experiment.pickers
    }
    users = {name: used for name, used in users.items() if used}
    if not users:
        return None
    instants = sorted({at for used in users.values() for at in used})
    rows = [
        _row(format_instant(at), name, used[at])
        for at in instants
        for name, used in users.items()
        if at in used
    ]
    rows += [_row("total", name, _sum(used)) for name, used in users.items()]
    notes = (
        ("- means unavailable. Totals sum reported counts.",)
        if any("-" in row[3:] for row in rows)
        else ()
    )
    return Table("tokens", HEADER, tuple(rows), notes, labels=2)


def _sum(used: Mapping[datetime, TokenUse]) -> TokenUse:
    return sum(used.values(), TokenUse())


def _row(label: str, name: str, use: TokenUse) -> tuple[str, ...]:
    counts = (use.input, use.output, use.cache_creation, use.cache_read)
    return (
        label,
        name,
        str(use.sessions),
        *("-" if count is None else f"{count:,}" for count in counts),
    )
