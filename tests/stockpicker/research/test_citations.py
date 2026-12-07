from datetime import UTC, date, datetime

from stockpicker.research.citations import (
    NO_KIND,
    NO_SOURCE,
    NO_URL,
    UNDATED,
    Item,
    Source,
    check,
    cite,
    sections,
)

CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
ALLOWED = ("filing", "company", "news")
GOOD = "- Revenue rose. [source: filing 2026-10-30 https://example.com/10-q]"

TEXT = f"""\
# AAPL ticker feed

Assembled for 2026-12-01T13:30:00Z.

## News

{GOOD}
- No source at all.
- Undated. [source: news https://example.com/undated]
- Later. [source: news 2026-12-02 https://example.com/later]
- A blog. [source: blog 2026-11-30 https://example.com/blog]
- Same day, early. [source: news 2026-12-01T12:00Z https://example.com/early]
- Same day, no time. [source: news 2026-12-01 https://example.com/today]
- A bullet that wraps
  onto a second line. [source: company 2026-11-30 https://example.com/pr]

A paragraph, uncited.

## Company file update

Update: no.
"""


def item(text: str) -> Item:
    return Item("News", text)


def test_the_check_drops_each_bad_item_with_its_reason_and_keeps_the_rest_intact() -> None:
    checked = check(sections(TEXT), ["News"], ALLOWED, CUTOFF)
    kept = [k.item.text for k in checked.items("News")]
    assert kept == [
        GOOD,
        "- Same day, early. [source: news 2026-12-01T12:00Z https://example.com/early]",
        "- A bullet that wraps\n  onto a second line. [source: company 2026-11-30 https://example.com/pr]",
    ]
    reasons = [(d.item.text.splitlines()[0], d.reason) for d in checked.drops]
    assert reasons == [
        ("- No source at all.", NO_SOURCE),
        ("- Undated. [source: news https://example.com/undated]", UNDATED),
        (
            "- Later. [source: news 2026-12-02 https://example.com/later]",
            "the source is dated 2026-12-02, after the cutoff 2026-12-01T13:30:00Z",
        ),
        (
            "- A blog. [source: blog 2026-11-30 https://example.com/blog]",
            "the source kind 'blog' is not allowed",
        ),
        (
            "- Same day, no time. [source: news 2026-12-01 https://example.com/today]",
            "the source is dated 2026-12-01, after the cutoff 2026-12-01T13:30:00Z",
        ),
        ("A paragraph, uncited.", NO_SOURCE),
    ]
    assert all(d.item.section == "News" for d in checked.drops)
    assert checked.sections_data()[0]["items"][0] == {
        "text": GOOD,
        "source": {"kind": "filing", "published": "2026-10-30", "url": "https://example.com/10-q"},
    }


def test_the_kinds_allowed_are_the_universes() -> None:
    assert isinstance(cite(item(GOOD), ("filing",), CUTOFF), Source)
    assert cite(item(GOOD), ("news",), CUTOFF) == "the source kind 'filing' is not allowed"


def test_a_tag_needs_a_url_a_kind_and_a_real_date() -> None:
    assert cite(item("- x [source: news 2026-11-30]"), ALLOWED, CUTOFF) == NO_URL
    assert cite(item("- x [source: 2026-11-30 https://e.com/a]"), ALLOWED, CUTOFF) == NO_KIND
    assert cite(item("- x [source: news 2026-13-40 https://e.com/a]"), ALLOWED, CUTOFF) == (
        "the source date '2026-13-40' is not a date"
    )


def test_every_tag_must_pass_and_the_last_names_the_source() -> None:
    later = "[source: news 2026-12-05 https://e.com/later]"
    early = "[Source: News, 2026-11-30, https://e.com/b]"
    blog = "[source: blog 2026-11-30 https://e.com/a]"
    assert cite(item(f"- Leak {later} and context {early}"), ALLOWED, CUTOFF) == (
        "the source is dated 2026-12-05, after the cutoff 2026-12-01T13:30:00Z"
    )
    assert cite(item(f"- x {blog} {early}"), ALLOWED, CUTOFF) == (
        "the source kind 'blog' is not allowed"
    )
    first = "[source: filing 2026-11-01 https://e.com/a]"
    source = cite(item(f"- x {first} {early}"), ALLOWED, CUTOFF)
    assert source == Source("news", "2026-11-30", "https://e.com/b")
    assert isinstance(source, Source)
    assert source.day == date(2026, 11, 30)
    assert source.latest == datetime(2026, 12, 1, tzinfo=UTC)


def test_nothing_material_is_not_an_item_and_a_missing_section_keeps_nothing() -> None:
    text = "# T\n\n## News\n\nNothing material.\n\n## Other\n\n- y\n"
    found = sections(text)
    assert [s.heading for s in found] == ["News", "Other"]
    assert found[0].items() == []
    checked = check(found, ["News", "Missing"], ALLOWED, CUTOFF)
    assert checked.kept == (("News", ()), ("Missing", ()))
    assert checked.drops == ()


def test_a_numbered_item_stands_alone_and_a_bulleted_nothing_material_is_no_item() -> None:
    text = (
        "# T\n\n## News\n\n- Nothing material.\n\n## Other\n\n"
        "1. One. [source: news 2026-11-30 https://e.com/1]\n2. Two, uncited.\n"
    )
    news, other = sections(text)
    assert news.items() == []
    assert [i.text for i in other.items()] == [
        "1. One. [source: news 2026-11-30 https://e.com/1]",
        "2. Two, uncited.",
    ]


def test_sub_headings_and_table_rules_are_not_items_and_each_row_is_one() -> None:
    text = (
        "# T\n\n## Debates\n\n### Bull case\n\n- Up. [source: news 2026-11-30 https://e.com/u]\n"
        "### Bear case\n| Risk | Source |\n| --- | :---: |\n"
        "| Rates [source: news 2026-11-29 https://e.com/r] |\n| Uncited |\n"
    )
    (debates,) = sections(text)
    assert [i.text for i in debates.items()] == [
        "- Up. [source: news 2026-11-30 https://e.com/u]",
        "| Risk | Source |",
        "| Rates [source: news 2026-11-29 https://e.com/r] |",
        "| Uncited |",
    ]
