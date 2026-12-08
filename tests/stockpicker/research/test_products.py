from datetime import UTC, datetime, timedelta

import pytest

from stockpicker.core.timeutil import format_instant
from stockpicker.research.bar import LIMITS
from stockpicker.research.citations import sections
from stockpicker.research.products import (
    COMPANY_PRODUCT,
    COMPANY_SECTIONS,
    FLAG_SECTION,
    KIND_TEXT,
    LATEST_QUARTER,
    MARKET,
    MARKET_PRODUCT,
    MATERIAL_EVENTS,
    NO_FIGURES,
    PRODUCTS,
    TICKER_PRODUCT,
    Flag,
    Product,
    covering,
    flagged,
    prompt,
    read_flag,
    structure,
    template,
)
from stockpicker.universe.definition import Budget

CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
SINCE = CUTOFF - timedelta(days=1)
ALL = ("filing", "company", "news")
SUBJECTS = {MARKET_PRODUCT.name: MARKET, TICKER_PRODUCT.name: "AAPL", COMPANY_PRODUCT.name: "AAPL"}
BUDGET = Budget(searches=7, fetches=9, turns=30)


@pytest.mark.parametrize("product", PRODUCTS.values(), ids=PRODUCTS.keys())
def test_each_prompt_names_the_cutoff_and_window_and_forbids_figures(product: Product) -> None:
    subject = SUBJECTS[product.name]
    text = prompt(product, subject, (SINCE, CUTOFF), ("filing", "news"), BUDGET)
    assert f"The cutoff is {format_instant(CUTOFF)}" in text
    assert NO_FIGURES in text
    assert "valuation multiples" in NO_FIGURES
    assert "share prices" in NO_FIGURES
    assert "[source: <kind> <date> <url>]" in text
    assert KIND_TEXT["filing"] in text
    assert KIND_TEXT["news"] in text
    assert KIND_TEXT["company"] not in text
    assert f"the file `{product.output}`" in text
    assert text.endswith(template(product, subject, CUTOFF))
    if product is not COMPANY_PRODUCT:
        assert format_instant(SINCE) in text


@pytest.mark.parametrize("product", PRODUCTS.values(), ids=PRODUCTS.keys())
def test_each_prompt_states_its_budget_and_what_every_fetch_asks_for(product: Product) -> None:
    text = " ".join(prompt(product, SUBJECTS[product.name], (SINCE, CUTOFF), ALL, BUDGET).split())
    assert "Your budget is 7 web searches and 9 web fetches" in text
    assert "once it is spent, write the file with what you have" in text
    assert (
        "Ask every web fetch for the page's publication date as the page shows it, its"
        " publisher, and the passage you use, quoted." in text
    )
    other = prompt(product, SUBJECTS[product.name], (SINCE, CUTOFF), ALL, Budget(3, 4, 5))
    assert "3 web searches and 4 web fetches" in " ".join(other.split())


@pytest.mark.parametrize("product", PRODUCTS.values(), ids=PRODUCTS.keys())
def test_each_template_has_the_headings_the_check_expects(product: Product) -> None:
    subject = SUBJECTS[product.name]
    filled = template(product, subject, CUTOFF)
    lines = [line for line in filled.splitlines() if line.startswith("#")]
    assert tuple(lines) == product.headings(subject)
    assert f"Assembled for {format_instant(CUTOFF)}." in filled
    assert structure(product, subject, filled) == ()
    assert [s.heading for s in sections(filled)][: len(product.sections)] == list(product.sections)


def test_a_ticker_feed_with_a_company_file_is_told_what_it_covers_and_the_flags_rule() -> None:
    assembled = CUTOFF - timedelta(days=3)
    events = (
        "- A deal was agreed. [source: news 2026-11-20 https://example.com/deal]\n"
        "- A new chief. [source: company 2026-11-21 https://example.com/chief]"
    )
    told = covering(TICKER_PRODUCT, assembled, events)
    text = prompt(told, "AAPL", (SINCE, CUTOFF), ALL, BUDGET)
    assert events in text
    flat = " ".join(text.split())
    assert f"a standing deep dive, assembled for {format_instant(assembled)}." in flat
    assert f'Its "{MATERIAL_EVENTS}" section reads:' in flat
    assert (
        "write `Update: yes. <why>` only for material news published after"
        f" {format_instant(assembled)} or not covered in the deep dive. A story it already"
        " covers is `Update: no.`" in flat
    )
    # The template still ends the prompt, with its title the first `#` line.
    assert text.endswith(template(TICKER_PRODUCT, "AAPL", CUTOFF))
    assert next(line for line in text.splitlines() if line.startswith("# ")) == (
        "# AAPL ticker feed"
    )


def test_a_ticker_feed_without_a_company_file_is_told_nothing_about_one() -> None:
    text = " ".join(prompt(TICKER_PRODUCT, "AAPL", (SINCE, CUTOFF), ALL, BUDGET).split())
    assert "deep dive, assembled for" not in text
    assert MATERIAL_EVENTS not in text
    assert "<company_file_events>" not in text
    assert "not covered in" not in text


def test_a_company_file_rewritten_on_its_feeds_flag_is_told_the_reason() -> None:
    reason = "A deal was agreed after the deep dive was assembled."
    text = prompt(flagged(COMPANY_PRODUCT, reason), "AAPL", (SINCE, CUTOFF), ALL, BUDGET)
    assert f"<flagged_news>\n{reason}\n</flagged_news>" in text
    flat = " ".join(text.split())
    assert "rewritten because the company's ticker feed for this cutoff flagged news" in flat
    assert f'quarterly results and guidance under "{LATEST_QUARTER}"' in flat
    assert f'any other such news under "{MATERIAL_EVENTS}"' in flat
    assert text.endswith(template(COMPANY_PRODUCT, "AAPL", CUTOFF))


def test_a_company_file_written_without_a_flag_is_told_of_none() -> None:
    text = prompt(COMPANY_PRODUCT, "AAPL", (SINCE, CUTOFF), ALL, BUDGET)
    assert "<flagged_news>" not in text
    assert "is being rewritten" not in text


def test_the_company_file_sections_are_the_bars() -> None:
    assert COMPANY_PRODUCT.sections == COMPANY_SECTIONS
    assert tuple(limit.section for limit in LIMITS) == COMPANY_SECTIONS
    assert TICKER_PRODUCT.headings("AAPL")[-1] == f"## {FLAG_SECTION}"


def test_the_structure_check_names_what_is_wrong() -> None:
    product = MARKET_PRODUCT
    assert structure(product, MARKET, None) == ("market-feed.md is missing or not UTF-8 text",)
    assert structure(product, MARKET, "  \n") == ("market-feed.md is missing or not UTF-8 text",)
    assert structure(product, MARKET, "# Other\n") == (
        "market-feed.md does not start with '# Market feed'",
    )
    text = template(product, MARKET, CUTOFF).replace("## Rates\n", "")
    assert structure(product, MARKET, text) == (
        "market-feed.md lacks the heading '## Rates', in order",
    )


@pytest.mark.parametrize(
    ("line", "flag"),
    [
        ("Update: no.", Flag(False, None)),
        ("update: NO", Flag(False, None)),
        ("Update: yes. Results are out.", Flag(True, "Results are out.")),
        ("**Update: yes.** Results are out.", Flag(True, "Results are out.")),
        ("- Update: yes — a new CEO", Flag(True, "a new CEO")),
        ("Update: yes.", f"the {FLAG_SECTION!r} flag says yes but gives no reason"),
        (
            "Maybe.",
            f"the {FLAG_SECTION!r} section does not start with 'Update: yes' or 'Update: no'",
        ),
    ],
)
def test_the_flag_is_read_from_its_section(line: str, flag: Flag | str) -> None:
    text = template(TICKER_PRODUCT, "AAPL", CUTOFF).replace("Update: no.", line)
    assert read_flag(sections(text)) == flag
    problems = structure(TICKER_PRODUCT, "AAPL", text)
    assert problems == (() if isinstance(flag, Flag) else (flag,))


def test_a_feed_without_its_flag_section_has_no_flag() -> None:
    assert isinstance(read_flag(sections("# AAPL ticker feed\n\n## News\n")), str)
    assert Flag(True, "why").to_data() == {"update": True, "reason": "why"}
