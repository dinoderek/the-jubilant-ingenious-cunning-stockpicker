"""The `tokens` metric: model sessions and tokens per tick, by picker run and for research.

One row per tick and user: each picker run with a `session` event at that tick,
then `research` when a dossier was refreshed. Then one total row per user.
Baselines run no picker sessions, so they have no rows of their own; an
experiment with neither picker sessions nor refreshes has no table.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from stockpicker.core.timeutil import format_instant
from stockpicker.report.history import ExperimentHistory, TokenUse, picker_tokens, research_tokens
from stockpicker.report.registry import Table, register

RESEARCH = "research"
HEADER = ("as of", "by", "sessions", "input", "output", "cache write", "cache read")
NOTE = "research is shared by every run of the experiment and counted once"


@register("tokens", order=20)
def tokens(experiment: ExperimentHistory) -> Table | None:
    """The experiment's token table, or None if it ran no model sessions."""
    users: dict[str, dict[datetime, TokenUse]] = {
        run.run: picker_tokens(run) for run in experiment.pickers
    }
    users[RESEARCH] = research_tokens(experiment)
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
    notes = (NOTE,) if RESEARCH in users else ()
    return Table("tokens", HEADER, tuple(rows), notes, labels=2)


def _sum(used: Mapping[datetime, TokenUse]) -> TokenUse:
    return sum(used.values(), TokenUse())


def _row(label: str, name: str, use: TokenUse) -> tuple[str, ...]:
    counts: Iterable[int] = (use.input, use.output, use.cache_creation, use.cache_read)
    return (label, name, str(use.sessions), *(f"{count:,}" for count in counts))
