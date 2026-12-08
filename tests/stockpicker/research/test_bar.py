from datetime import UTC, date, datetime, timedelta

from stockpicker.research.bar import NO_FILE, flagging, problems, trigger
from stockpicker.research.citations import Source
from stockpicker.research.products import (
    BUSINESS,
    COMING_EVENTS,
    COMPANY_SECTIONS,
    LATEST_QUARTER,
    MATERIAL_EVENTS,
    Flag,
)

FILE_AT = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
EARNINGS = datetime(2026, 10, 30, 20, 30, tzinfo=UTC)


def dated(day: date) -> tuple[Source, ...]:
    return (Source("filing", day.isoformat(), "https://example.com/a"),)


def fresh() -> dict[str, tuple[Source, ...]]:
    """A complete file: every section cites the earnings day's filing and a page of the day
    before the file."""
    recent = FILE_AT.date() - timedelta(days=1)
    return {section: dated(EARNINGS.date()) + dated(recent) for section in COMPANY_SECTIONS}


def test_a_complete_fresh_file_meets_the_bar() -> None:
    assert problems(FILE_AT, fresh(), [EARNINGS]) == ()
    assert problems(FILE_AT, fresh(), []) == ()


def test_a_missing_or_uncited_section_fails_but_material_events_may_be_empty() -> None:
    cited = fresh()
    del cited[BUSINESS]
    cited[COMING_EVENTS] = ()
    cited[MATERIAL_EVENTS] = ()
    assert problems(FILE_AT, cited, [EARNINGS]) == (
        "it has no 'Business profile' section",
        "'Coming events' cites no kept source",
    )


def test_a_section_whose_newest_source_is_past_its_limit_fails() -> None:
    cited = fresh()
    cited[BUSINESS] = dated(date(2025, 10, 1))
    cited[COMING_EVENTS] = dated(date(2026, 7, 1)) + dated(date(2026, 11, 2))
    assert problems(FILE_AT, cited, [EARNINGS]) == (
        "'Business profile': its newest source, 2025-10-01, is more than 400 days older than"
        " the file",
    )
    cited[COMING_EVENTS] = dated(date(2026, 7, 1))
    assert problems(FILE_AT, cited, [])[1:] == (
        "'Coming events': its newest source, 2026-07-01, is more than 120 days older than the file",
    )


def test_the_latest_quarter_must_cite_the_latest_earnings_report() -> None:
    cited = fresh()
    cited[LATEST_QUARTER] = dated(date(2026, 10, 29))
    assert problems(FILE_AT, cited, [EARNINGS]) == (
        "'Latest quarter': its newest source, 2026-10-29, predates the latest earnings date"
        " 2026-10-30",
    )
    assert problems(FILE_AT, cited, []) == ()


def test_a_file_older_than_the_latest_earnings_date_fails_whatever_its_sections() -> None:
    later = FILE_AT + timedelta(days=60)
    assert problems(FILE_AT, fresh(), [EARNINGS, later]) == (
        "it was assembled for 2026-12-01T13:30:00Z, before the latest earnings date"
        " 2027-01-30T13:30:00Z",
    )


def test_a_file_is_rewritten_when_missing_flagged_or_below_the_bar_and_kept_otherwise() -> None:
    assert trigger(None, None) == NO_FILE
    assert trigger(None, Flag(False, None)) == NO_FILE
    assert trigger((), Flag(True, "a new CEO")) == "the ticker feed flags it: a new CEO"
    assert trigger(("no section",), None) == "it is below the minimum bar: no section"
    assert trigger(("no section",), Flag(False, None)) == "it is below the minimum bar: no section"
    assert trigger((), Flag(False, None)) is None
    assert trigger((), None) is None


def test_the_flag_is_why_a_file_is_rewritten_only_when_it_says_update_and_a_file_exists() -> None:
    yes = Flag(True, "a new CEO")
    assert flagging(yes, ())
    assert flagging(yes, ("no section",))
    assert not flagging(yes, None)
    assert not flagging(Flag(False, None), ())
    assert not flagging(None, ("no section",))
