"""Report metrics: one registry, filled by the metrics themselves.

A metric turns one experiment's history (`stockpicker.report.history`) into a
`Table`, or None when it has nothing to show, and is registered under its name
with `@register("<name>")`. Every module of the `stockpicker.report` package is
imported before the registry is read, so a new metric is a new module here and
needs no edit anywhere else; a metric defined elsewhere, such as in a test,
registers when its module is imported. The report shows each experiment's
tables by `order`, then name.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

import stockpicker.report
from stockpicker.report.history import ExperimentHistory

_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")


@dataclass(frozen=True)
class Table:
    """A metric's output: a title, column headings, rows of cells, and notes under it.

    Every row has one cell per heading; the first `labels` columns are left-aligned,
    the rest right-aligned.
    """

    title: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    notes: tuple[str, ...] = ()
    labels: int = 1

    def __post_init__(self) -> None:
        for row in self.rows:
            if len(row) != len(self.header):
                raise ValueError(
                    f"{self.title}: a row has {len(row)} cells, not {len(self.header)}"
                )


Metric = Callable[[ExperimentHistory], Table | None]
M = TypeVar("M", bound=Metric)


@dataclass(frozen=True)
class Registered:
    """A registered metric: its name, its place in the report, and the metric itself."""

    name: str
    order: int
    metric: Metric


_METRICS: dict[str, Registered] = {}


def register(name: str, order: int = 100) -> Callable[[M], M]:
    """Registers a metric under a name, shown by `order`; a name taken twice is a ValueError."""
    if not _NAME.fullmatch(name):
        raise ValueError(f"a metric name is lower-case letters, digits and -, got {name!r}")

    def add(metric: M) -> M:
        if name in _METRICS:
            raise ValueError(f"report metric {name!r} is registered twice")
        _METRICS[name] = Registered(name, order, metric)
        return metric

    return add


def metrics() -> list[Registered]:
    """Every registered metric, by order then name, after importing every module of
    this package."""
    for module in pkgutil.iter_modules(stockpicker.report.__path__, "stockpicker.report."):
        importlib.import_module(module.name)
    return sorted(_METRICS.values(), key=lambda m: (m.order, m.name))
