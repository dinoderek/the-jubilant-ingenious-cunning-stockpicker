"""The verified-source cache: which earlier reviews' confirmations a review is given."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.research.citations import Source
from stockpicker.research.outputs import OutputKey, file_output
from stockpicker.research.products import COMPANY_FILE, MARKET_FEED, TICKER_FEED
from stockpicker.research.verified import Reviewer, Scope, Verified, lookup

CUTOFF = datetime(2026, 12, 2, 13, 30, tzinfo=UTC)
EARLIER, EARLIEST = CUTOFF - timedelta(days=1), CUTOFF - timedelta(days=2)
REVIEWER = Reviewer(4, "sonnet", "low")
URL = "https://example.com/a"
SOURCE = Source("news", "2026-11-30", URL)
FEEDS = frozenset({MARKET_FEED, TICKER_FEED})


def settings(reviewer: Reviewer = REVIEWER, /, **identity: Any) -> dict[str, Any]:
    return {
        "review_version": reviewer.version,
        "reviewer": {"model": reviewer.model, "effort": reviewer.effort, **identity},
    }


def verdict(**fields: Any) -> dict[str, Any]:
    """A kept item's verdict with its source confirmed on its record, but for `fields`."""
    return {
        "section": "News",
        **SOURCE.to_data(),
        "source": "confirmed",
        "checked": "record",
        "verdict": "keep",
        "verified": None,
        **fields,
    }


def output(
    data: DataDir,
    at: datetime,
    verdicts: list[dict[str, Any]],
    product: str = TICKER_FEED,
    **key: Any,
) -> None:
    """Files an output at `at` holding `verdicts`, under the reviewer's settings unless
    `key` gives others, or another universe or subject."""
    fields = {"universe": "small", "subject": "AAPL", "settings": settings(), **key}
    filed_under = OutputKey(
        fields["universe"],
        at,
        at - timedelta(days=1),
        product,
        fields["subject"],
        fields["settings"],
    )
    file_output(data, filed_under, {"outcome": "saved", "sections": [], "verdicts": verdicts})


def scope(earlier: frozenset[str] = frozenset()) -> Scope:
    return Scope("small", CUTOFF, REVIEWER, earlier)


def test_a_source_confirmed_at_an_earlier_instant_is_verified_at_the_earliest_one(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    output(data, EARLIER, [verdict(url="https://www.example.com/a/", checked="fetch")])
    # The wording verdict does not matter: the source was confirmed.
    output(data, EARLIEST, [verdict(verdict="drop")], subject="MSFT")
    found = lookup(data, scope())
    assert found.of(SOURCE) == EARLIEST
    assert found.of(Source("news", "2026-11-30", "http://example.com/a#top")) == EARLIEST


def test_a_source_matches_only_on_the_same_url_date_and_kind(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    output(data, EARLIER, [verdict()])
    found = lookup(data, scope())
    assert found.of(Source("news", "2026-11-30", URL + "?page=2")) is None
    assert found.of(Source("news", "2026-11-30T10:00Z", URL)) is None
    assert found.of(Source("news", "2026-11-29", URL)) is None
    assert found.of(Source("company", "2026-11-30", URL)) is None


def test_only_the_same_universes_reviews_under_the_same_reviewer_settings_count(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    for other in (
        Reviewer(4, "sonnet", "medium"),
        Reviewer(4, "opus", "low"),
        Reviewer(3, "sonnet", "low"),
    ):
        output(data, EARLIER, [verdict()], settings=settings(other))
    output(data, EARLIER, [verdict()], universe="other")
    output(data, EARLIER, [verdict()], settings={})
    assert lookup(data, scope()).of(SOURCE) is None
    output(data, EARLIER, [verdict()])
    assert lookup(data, scope()).of(SOURCE) == EARLIER


def test_an_unconfirmed_source_or_one_itself_taken_as_verified_confirms_nothing(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    output(data, EARLIER, [verdict(source="unconfirmed", checked="fetch", verdict="drop")])
    output(data, EARLIER, [verdict(checked="verified")], subject="MSFT")
    output(data, EARLIER, [], product=MARKET_FEED, subject="market")
    assert lookup(data, scope()).of(SOURCE) is None


def test_confirmations_require_the_same_reviewer_backend_and_treat_omission_as_claude(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    codex = replace(scope(), reviewer=replace(REVIEWER, backend="codex"))
    output(data, EARLIEST, [verdict()], settings=settings(provider=None))
    assert lookup(data, scope()).of(SOURCE) is None
    output(data, EARLIER, [verdict()], settings=settings(provider="claude"))
    assert lookup(data, scope()).of(SOURCE) == EARLIER
    assert lookup(data, codex).of(SOURCE) is None
    output(data, EARLIEST, [verdict()])
    assert lookup(data, scope()).of(SOURCE) == EARLIEST
    assert lookup(data, codex).of(SOURCE) is None
    output(data, EARLIER, [verdict()], settings=settings(provider="codex"))
    assert lookup(data, codex).of(SOURCE) == EARLIER


@pytest.mark.parametrize("backend_fields", [{}, {"provider": "codex"}])
def test_a_later_instant_or_the_same_stage_never_counts_and_an_earlier_stage_does(
    tmp_path: Path, backend_fields: dict[str, str]
) -> None:
    data = DataDir(tmp_path)
    reviewer = replace(REVIEWER, backend=backend_fields.get("provider", "claude"))
    review_settings = settings(**backend_fields)
    output(data, CUTOFF + timedelta(days=1), [verdict()], settings=review_settings)
    output(data, CUTOFF, [verdict()], settings=review_settings)
    output(
        data, CUTOFF, [verdict(url="https://example.com/b")], COMPANY_FILE, settings=review_settings
    )
    # A feed's review at this instant: the other feeds are of its own stage.
    assert lookup(data, replace(scope(), reviewer=reviewer)).of(SOURCE) is None
    # A company file's: the feeds are an earlier stage; another company file is not.
    found = lookup(data, replace(scope(FEEDS), reviewer=reviewer))
    assert found.of(SOURCE) == CUTOFF
    assert found.of(Source("news", "2026-11-30", "https://example.com/b")) is None


def test_with_no_earlier_review_nothing_is_verified(tmp_path: Path) -> None:
    assert lookup(DataDir(tmp_path), scope(FEEDS)).of(SOURCE) is None
    assert Verified().of(SOURCE) is None
