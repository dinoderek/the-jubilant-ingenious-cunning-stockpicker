"""The `research` and `disagreements` metrics: the research behind the packages an
experiment's runs were served (`stockpicker.report.history`).

`research` lists every session of those outputs, researcher's and reviewer's, with
its web searches, fetches and transcript pointer, then totals by product and purpose.
A session recorded before they were counted shows `-`.

`disagreements` lists each sampled item whose page, fetched anyway, disagreed with
the record or earlier verification it came with, under a note of how many items
were sampled; an experiment whose research sampled none has no table.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import wraps
from typing import Any

from stockpicker.ledger.events import LedgerError
from stockpicker.report.history import ExperimentHistory
from stockpicker.report.registry import Metric, Table, register

SESSIONS = ("as of", "product", "subject", "purpose", "round", "searches", "fetches", "transcript")
DISAGREEMENTS = (
    "as of",
    "product",
    "subject",
    "evidence",
    "verdict",
    "kind",
    "cited date",
    "url",
    "difference",
)
UNCOUNTED = "-"
_COUNTS = ("searches", "fetches")


def _reading(metric: Metric) -> Metric:
    """The metric, with a record it cannot read reported as a `LedgerError`."""

    @wraps(metric)
    def read(experiment: ExperimentHistory) -> Table | None:
        try:
            return metric(experiment)
        except (KeyError, TypeError, AttributeError) as error:
            raise LedgerError(
                f"a research output is not what the report reads: {error!r}"
            ) from error

    return read


@register("research", order=30)
@_reading
def research(experiment: ExperimentHistory) -> Table | None:
    """The experiment's research sessions, or None if it has none."""
    rows: list[tuple[str, ...]] = []
    totals: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for output in experiment.research:
        head = (str(output["instant"]), str(output["product"]), str(output["subject"]))
        for session in output["sessions"]:
            purpose = str(session["purpose"])
            counted = (_shown(session.get(name)) for name in _COUNTS)
            transcript = _shown(session.get("transcript"))
            rows.append((*head, purpose, str(session["round"]), *counted, transcript))
            totals.setdefault((head[1], purpose), []).append(session)
    if not rows:
        return None
    rows += [
        ("total", product, "", purpose, "", *(_total(sessions, name) for name in _COUNTS), "")
        for (product, purpose), sessions in totals.items()
    ]
    return Table("research sessions", SESSIONS, tuple(rows), (), labels=4)


@register("disagreements", order=40)
@_reading
def disagreements(experiment: ExperimentHistory) -> Table | None:
    """The experiment's sample disagreements, or None if its research sampled nothing."""
    sampled = sum(
        one.get("sampled", 0) for output in experiment.research for one in output.get("rounds", ())
    )
    rows = tuple(
        _row(output, found)
        for output in experiment.research
        for found in output.get("disagreements", ())
    )
    if not sampled and not rows:
        return None
    note = f"sampled items: {sampled}; disagreements: {len(rows)}"
    return Table("sample disagreements", DISAGREEMENTS, rows, (note,), len(DISAGREEMENTS))


def _row(output: Mapping[str, Any], found: Mapping[str, Any]) -> tuple[str, ...]:
    verified = found["verified"]
    return (
        str(output["instant"]),
        str(output["product"]),
        str(output["subject"]),
        "record" if verified is None else f"verified at {verified}",
        str(found["verdict"]),
        str(found["kind"]),
        str(found["published"]),
        str(found["url"]),
        " ".join(str(found["difference"]).split()),
    )


def _shown(count: Any) -> str:
    return UNCOUNTED if count is None else str(count)


def _total(sessions: list[Mapping[str, Any]], name: str) -> str:
    counted = [session[name] for session in sessions if session.get(name) is not None]
    return str(sum(counted)) if counted else UNCOUNTED
