"""The `research` and `disagreements` metrics, over fixture research outputs."""

from typing import Any

import pytest

from stockpicker.ledger.events import LedgerError
from stockpicker.report.history import ExperimentHistory
from stockpicker.report.registry import metrics
from stockpicker.report.render import render_table
from stockpicker.report.research import disagreements, research

AT, LATER = "2026-12-01T13:30:00Z", "2026-12-02T13:30:00Z"


def session(purpose: str, searches: int, fetches: int, round_: int = 1) -> dict[str, Any]:
    return {"purpose": purpose, "round": round_, "searches": searches, "fetches": fetches}


def disagreement(**fields: Any) -> dict[str, Any]:
    return {
        "kind": "news",
        "published": "2026-11-30",
        "url": "https://example.com/a",
        "record": "Published 2026-11-30.",
        "verified": None,
        "difference": "the record says 30 November,\n the page 29.",
        "verdict": "drop",
        **fields,
    }


def output(
    at: str, product: str, subject: str, sessions: list[dict[str, Any]], **extra: Any
) -> dict[str, Any]:
    head = {"instant": at, "product": product, "subject": subject}
    return {**head, "sessions": sessions, **extra}


def experiment(*outputs: dict[str, Any]) -> ExperimentHistory:
    return ExperimentHistory("e", (), outputs)


def test_each_research_session_is_listed_with_its_searches_and_fetches_then_totals() -> None:
    table = research(
        experiment(
            output(
                AT,
                "ticker_feed",
                "AAPL",
                [
                    {**session("research", 6, 5), "transcript": "sessions/x:1"},
                    session("review", 0, 1),
                ],
            ),
            output(
                LATER,
                "ticker_feed",
                "MSFT",
                [session("research", 4, 3), session("research", 2, 2, round_=2)],
            ),
        )
    )
    assert table is not None
    expected = """\
research sessions
  as of                 product      subject  purpose   round  searches  fetches    transcript
  2026-12-01T13:30:00Z  ticker_feed  AAPL     research      1         6        5  sessions/x:1
  2026-12-01T13:30:00Z  ticker_feed  AAPL     review        1         0        1             -
  2026-12-02T13:30:00Z  ticker_feed  MSFT     research      1         4        3             -
  2026-12-02T13:30:00Z  ticker_feed  MSFT     research      2         2        2             -
  total                 ticker_feed           research               12       10
  total                 ticker_feed           review                  0        1
"""
    assert render_table(table) == expected.splitlines()


def test_a_session_recorded_before_its_counts_shows_a_dash() -> None:
    old = {"purpose": "research", "round": 1}
    table = research(experiment(output(AT, "market_feed", "market", [old])))
    assert table is not None
    assert [row[-3:] for row in table.rows] == [("-", "-", "-"), ("-", "-", "")]


def test_the_disagreements_are_listed_with_how_many_items_were_sampled() -> None:
    table = disagreements(
        experiment(
            output(
                AT,
                "ticker_feed",
                "AAPL",
                [],
                rounds=[{"sampled": 2}, {"sampled": 1}],
                disagreements=[disagreement()],
            ),
            output(
                LATER,
                "company_file",
                "MSFT",
                [],
                rounds=[{"sampled": 4}],
                disagreements=[disagreement(record=None, verified=AT, verdict="keep")],
            ),
        )
    )
    assert table is not None
    assert table.title == "sample disagreements"
    assert table.rows == (
        (
            AT,
            "ticker_feed",
            "AAPL",
            "record",
            "drop",
            "news",
            "2026-11-30",
            "https://example.com/a",
            "the record says 30 November, the page 29.",
        ),
        (
            LATER,
            "company_file",
            "MSFT",
            f"verified at {AT}",
            "keep",
            "news",
            "2026-11-30",
            "https://example.com/a",
            "the record says 30 November, the page 29.",
        ),
    )
    assert table.notes == ("sampled items: 7; disagreements: 2",)


def test_a_sample_with_no_disagreement_says_so_and_no_sample_has_no_table() -> None:
    quiet = output(AT, "market_feed", "market", [], rounds=[{"sampled": 3}], disagreements=[])
    table = disagreements(experiment(quiet))
    assert table is not None
    assert (table.rows, table.notes) == ((), ("sampled items: 3; disagreements: 0",))
    older = output(AT, "market_feed", "market", [], rounds=[{"items": 1}])
    assert disagreements(experiment(older)) is None
    assert disagreements(experiment()) is None
    assert research(experiment()) is None
    assert research(experiment(older)) is None


def test_a_record_the_report_cannot_read_is_a_ledger_error() -> None:
    with pytest.raises(LedgerError, match="not what the report reads"):
        research(experiment({"instant": AT}))
    with pytest.raises(LedgerError, match="not what the report reads"):
        disagreements(experiment({"instant": AT, "disagreements": [{}]}))


def test_both_metrics_are_registered_after_the_picker_tables() -> None:
    names = [metric.name for metric in metrics()]
    assert names.index("tokens") < names.index("research") < names.index("disagreements")
