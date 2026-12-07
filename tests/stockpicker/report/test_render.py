"""The report as text: headings, aligned tables and notes."""

from stockpicker.ledger.events import run_event
from stockpicker.report.history import ExperimentHistory, RunHistory
from stockpicker.report.registry import Registered, Table
from stockpicker.report.render import render_report, render_table
from tests.stockpicker.report.scripted import START, start, usd


def test_an_empty_ledger_says_so() -> None:
    assert render_report([], []) == ["no runs in the ledger"]


def test_labels_are_left_aligned_and_values_right_aligned() -> None:
    table = Table(
        "t",
        ("as of", "by", "n"),
        (("x", "long-name", "1"), ("y", "z", "100")),
        ("a note",),
        labels=2,
    )
    assert render_table(table) == [
        "t",
        "  as of  by           n",
        "  x      long-name    1",
        "  y      z          100",
        "  a note",
    ]


def test_experiments_are_separated_and_a_metric_may_show_nothing() -> None:
    lonely = ExperimentHistory("a", (RunHistory("a.b", (start("a.b", "random", True, "a"),)),))
    busy = ExperimentHistory("b", (RunHistory("b.p", (start("b.p", "claude", False, "b"),)),))

    def only_b(experiment: ExperimentHistory) -> Table | None:
        return Table("only b", ("x",), ()) if experiment.name == "b" else None

    assert render_report([lonely, busy], [Registered("only-b", 1, only_b)]) == [
        "experiment a: 0 runs, 1 baseline",
        "  baselines: a.b (random)",
        "",
        "experiment b: 1 run, 0 baselines",
        "  runs: b.p (claude)",
        "",
        "only b",
        "  x",
    ]


def test_a_replay_run_is_labelled_in_the_heading() -> None:
    live = start("e.live", "claude", False, "e")
    replay = run_event("e.replay", START, usd("1"), experiment="e", kind="claude", replay=True)
    bare = run_event("e.bare", START, usd("1"), experiment="e", replay=True)
    runs = tuple(RunHistory(e.run, (e,)) for e in (live, replay, bare))
    assert render_report([ExperimentHistory("e", runs)], [])[:2] == [
        "experiment e: 3 runs, 0 baselines",
        "  runs: e.live (claude), e.replay (claude, replay), e.bare (replay)",
    ]
