"""Report metrics register in one place; a metric defined here needs no edit to any other
file."""

import io
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import run_event
from stockpicker.ledger.store import Ledger
from stockpicker.report.history import ExperimentHistory
from stockpicker.report.registry import Table, metrics, register
from tests.stockpicker.report.scripted import START, usd

EXPERIMENT = "registry-test"


@register("test-run-count", order=5)
def run_count(experiment: ExperimentHistory) -> Table | None:
    """A metric only this test module defines: how many runs the experiment has."""
    if experiment.name != EXPERIMENT:
        return None
    return Table("run count", ("runs",), ((str(len(experiment.runs)),),))


def test_the_built_in_metrics_are_found_without_being_imported_here() -> None:
    names = [metric.name for metric in metrics()]
    assert {"equity", "tokens", "test-run-count"} <= set(names)
    assert names.index("test-run-count") < names.index("equity") < names.index("tokens")


def test_a_metric_registered_in_a_test_module_appears_in_the_report(data_dir: Path) -> None:
    ledger = Ledger(DataDir(data_dir))
    for run in ("rt.a", "rt.b"):
        ledger.record(run_event(run, START, usd("10"), experiment=EXPERIMENT))
    out = io.StringIO()
    assert main(["report"], out=out) == 0
    text = out.getvalue()
    assert "\nrun count\n  runs\n  2\n" in text
    assert text.index("run count") < text.index("equity")


def test_a_name_registered_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="registered twice"):
        register("equity")(run_count)


def test_a_bad_name_is_refused() -> None:
    with pytest.raises(ValueError, match="lower-case"):
        register("Equity")


def test_a_row_must_fit_the_header() -> None:
    with pytest.raises(ValueError, match="a row has 2 cells, not 1"):
        Table("t", ("a",), (("1", "2"),))
