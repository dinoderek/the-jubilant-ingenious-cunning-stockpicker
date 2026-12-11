"""The three research products: their templates, prompts and structure.

| Product | Subject | Sections |
| --- | --- | --- |
| `market_feed` | `market` | `MARKET_SECTIONS` |
| `ticker_feed` | a symbol | `NEWS`, then the flag section `FLAG_SECTION` |
| `company_file` | a symbol | `COMPANY_SECTIONS`, the minimum bar's six |

A researcher session's whole task is its print prompt (`prompt`): write the
product's file (`Product.output`) in a fresh, empty workspace, filling the
template, which is headed by the cutoff it is assembled for. Every item ends
with a source tag (`stockpicker.research.citations`); the prompt names the
cutoff, the allowed kinds and the feed's window, and forbids price and
valuation figures. It states the session's budget of web searches and
fetches (`stockpicker.universe.definition.Budget`), a soft one: a session
over it still files its product, and its launch's turn limit is the hard
stop. It asks every web fetch for the page's publication date, its publisher
and the passage used, so the fetch's result shows them. A written product
must keep the template's title first and every heading in order
(`structure`). A ticker feed's flag section holds
one line, `Update: yes. <why>` or `Update: no.` (`read_flag`): whether the
company file needs rewriting. A ticker feed of a symbol with a company file
is also told (`covering`) the instant that file was assembled for and its
`MATERIAL_EVENTS` section, and flags only news the file does not cover. A
company file rewritten on that flag is told its reason (`flagged`), and covers
results and guidance under `LATEST_QUARTER`, any other news under `MATERIAL_EVENTS`.
Each backend's prompt version covers its prompt and template text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from stockpicker.core.timeutil import format_instant
from stockpicker.research.citations import NOTHING, Section, sections
from stockpicker.universe.definition import Budget

PROMPT_VERSION = 4
CODEX_PROMPT_VERSION = 5
MARKET = "market"
MARKET_FEED, TICKER_FEED, COMPANY_FILE = "market_feed", "ticker_feed", "company_file"
MISSING = "is missing or not UTF-8 text"

MARKET_SECTIONS = ("Indices", "Rates", "Macro releases", "Sector moves", "Events today")
NEWS = "News"
FLAG_SECTION = "Company file update"
BUSINESS = "Business profile"
LATEST_QUARTER = "Latest quarter"
BALANCE_SHEET = "Balance sheet and capital return"
COMING_EVENTS = "Coming events"
DEBATES = "Standing debates"
MATERIAL_EVENTS = "Material events since the last quarter"
COMPANY_SECTIONS = (
    BUSINESS,
    LATEST_QUARTER,
    BALANCE_SHEET,
    COMING_EVENTS,
    DEBATES,
    MATERIAL_EVENTS,
)

KIND_TEXT = {
    "filing": "`filing`: a company filing",
    "company": "`company`: a company press release or investor page",
    "news": "`news`: a news article that shows its publication date",
}
NO_FIGURES = (
    "Give no share prices, index levels, price moves, market values, valuation multiples"
    " or price targets: the pickers get prices elsewhere."
)
_FLAG = re.compile(r"update:\s*(yes|no)\b[\s.:;,\u2013\u2014-]*(.*)", re.IGNORECASE)


@dataclass(frozen=True)
class Product:
    """One research product: its name, file, title, item sections and what to research."""

    name: str
    output: str
    title: str
    """The `#` title; `{subject}` is the symbol."""
    sections: tuple[str, ...]
    """The sections that hold items, in order."""
    task: str
    """What to research; `{subject}`, `{since}` and `{cutoff}` are filled in."""
    guide: str = ""
    """What goes under each section, and anything else the product needs."""
    words: int = 600
    context: str = ""
    """Tick-specific guidance about a standing file or a rewrite."""

    def headings(self, subject: str) -> tuple[str, ...]:
        """The template's title and every `##` heading, in order."""
        flag = (f"## {FLAG_SECTION}",) if self.name == TICKER_FEED else ()
        return (
            "# " + self.title.format(subject=subject),
            *(f"## {s}" for s in self.sections),
            *flag,
        )


MARKET_PRODUCT = Product(
    name=MARKET_FEED,
    output="market-feed.md",
    title="Market feed",
    sections=MARKET_SECTIONS,
    task=(
        "Report what happened to the US stock market from {since} to the cutoff, and what"
        " is scheduled for the cutoff's trading day."
    ),
    guide="""\
- Indices: what moved the main US indices and why, in words.
- Rates: Treasury yields, the Federal Reserve and other central banks.
- Macro releases: economic data published in the window, against expectations.
- Sector moves: sectors and themes that led or lagged, and why.
- Events today: data releases, central-bank events and major earnings scheduled
  for the cutoff's trading day.""",
)
TICKER_PRODUCT = Product(
    name=TICKER_FEED,
    output="ticker-feed.md",
    title="{subject} ticker feed",
    sections=(NEWS,),
    task=(
        "Report the news about the company whose stock trades as {subject}, published from"
        " {since} to the cutoff."
    ),
    guide=f"""\
- {NEWS}: each material piece of news in the window. Search for news dated
  within the window, more than once if need be, before concluding there is
  none; then write `{NOTHING}` under it.
- {FLAG_SECTION}: one line. Write `Update: yes. <why>` if this news means the
  company's standing deep dive needs rewriting: quarterly results, a guidance
  change, a deal, a management change or another material event. Otherwise
  write `Update: no.` This line needs no source.""",
    words=400,
)
COMPANY_PRODUCT = Product(
    name=COMPANY_FILE,
    output="company-file.md",
    title="{subject} company file",
    sections=COMPANY_SECTIONS,
    task=(
        "Write the standing deep dive on the company whose stock trades as {subject}, as"
        " it stands at the cutoff."
    ),
    guide=f"""\
- {BUSINESS}: what it sells, its segments and their share of revenue, its
  geography; cite the latest annual report, at most 400 days old.
- {LATEST_QUARTER}: the most recently reported quarter: revenue, earnings per
  share, margins and segment figures against a year earlier; guidance; the
  main points from the earnings call. Cite that quarter's report or filing.
- {BALANCE_SHEET}: net debt, buybacks and the dividend, from the same filing.
- {COMING_EVENTS}: the next earnings date, and any scheduled investor day or
  regulatory decision, current at the cutoff.
- {DEBATES}: the main bull and bear arguments, and the known risks.
- {MATERIAL_EVENTS}: deals, management changes and guidance changes since
  the latest quarter's report; `{NOTHING}` if there were none.

{LATEST_QUARTER}, {BALANCE_SHEET} and {COMING_EVENTS} must each cite at
least one source that shows its date and was published on or after the
latest quarterly report, within 120 days of the cutoff; a page without a
date, such as an events calendar, does not count. Every other section but
{MATERIAL_EVENTS} must cite at least one dated source.""",
    words=1200,
)
PRODUCTS = {p.name: p for p in (MARKET_PRODUCT, TICKER_PRODUCT, COMPANY_PRODUCT)}

_TASK = """\
You are a researcher for a stock-picking experiment. The cutoff is {cutoff}:
write as if it were that instant. Use only what was published at or before the
cutoff, and never mention anything that happened later.

{task}

"""

_RULES = """\
Your budget is {searches} web searches and {fetches} web fetches: plan them, stay
within it, and once it is spent, write the file with what you have. Ask every web
fetch for the page's publication date as the page shows it, its publisher, and
the passage you use, quoted.

Use web search and web fetch, then write the file `{output}` in the current
directory, filling the template below. Keep its title, its first line and
every `##` heading, in order. Under each heading, write one bullet point per
fact, with no sub-headings or tables, and end each bullet with its source, written exactly as
`[source: <kind> <date> <url>]`:

- kind, one of:
{kinds}
- date: the publication date shown on the source, as YYYY-MM-DD; for a source
  published on the cutoff's day, its time in UTC as YYYY-MM-DDTHH:MMZ.
- url: the page you read it on.

A bullet without such a source, or whose source is undated, published after
the cutoff or of another kind, is dropped. Under a heading with nothing to
report, write `{nothing}`.

"""

_WRAP_UP = """\
{no_figures} Give facts and context, not a recommendation to buy or sell. Keep
it under {words} words. Write the file once, then stop.

"""

_TEMPLATE = """\
Template:

{template}"""

PROMPT = _TASK + _RULES + "{guide}{context}\n\n" + _WRAP_UP + _TEMPLATE
_CODEX_PROMPT = _RULES + "{guide}\n\n" + _WRAP_UP + _TASK + "{context}" + _TEMPLATE


COVERED = """\
This company has a standing deep dive, assembled for {instant}. Its other
sections, not shown here, set out the business, the latest quarter, the balance
sheet, the coming events and the standing debates as of then, so results and
guidance reported before then are covered. Its "{section}"
section reads:

<company_file_events>
{events}
</company_file_events>

For this company the flag's rule is narrower: write `Update: yes. <why>` only
for material news published after {instant} or not covered in the deep
dive. A story it already covers is `Update: no.`, however recent the article
about it; only a new development in that story, published after
{instant}, is not covered. The deep dive decides the flag alone: report the
window's news under {news} whether or not it covers it, citing pages you read,
not its sources."""


def covering(product: Product, instant: datetime, events: str) -> Product:
    """The ticker feed `product` told what its symbol's company file, assembled for
    `instant`, already covers: `events` is the file's `MATERIAL_EVENTS` section as
    served. Its flag then marks only news the file does not cover."""
    told = COVERED.format(
        instant=format_instant(instant), section=MATERIAL_EVENTS, events=events, news=NEWS
    )
    return replace(product, context=told)


FLAGGED = """\
This deep dive is being rewritten because the company's ticker feed for this
cutoff flagged news that the previous version does not cover. The feed's reason:

<flagged_news>
{reason}
</flagged_news>

Research that news. If sources dated by the cutoff bear it out, cover it:
quarterly results and guidance under "{quarter}", and any other such news under
"{section}", whatever other section it also belongs to, because that section is
what the next ticker feed is shown of this file."""


def flagged(product: Product, reason: str) -> Product:
    """The company file `product` told why its ticker feed flagged it for a rewrite,
    `reason`, so that the rewrite covers that news: results and guidance under
    `LATEST_QUARTER`, anything else under `MATERIAL_EVENTS`, which the next feed is shown."""
    told = FLAGGED.format(reason=reason, quarter=LATEST_QUARTER, section=MATERIAL_EVENTS)
    return replace(product, context=told)


def template(product: Product, subject: str, cutoff: datetime) -> str:
    """The template a session fills: the title, the cutoff it is assembled for, the
    headings, and a ticker feed's default flag."""
    title, *headings = product.headings(subject)
    head = [title, f"Assembled for {format_instant(cutoff)}."]
    if product.name == TICKER_FEED:
        headings[-1] += "\n\nUpdate: no."
    return "\n\n".join([*head, *headings]) + "\n"


def prompt(
    product: Product,
    subject: str,
    window: tuple[datetime, datetime],
    allowed: Sequence[str],
    budget: Budget,
) -> str:
    """The session's whole task: `product` for `subject`, over the window from the previous
    cutoff to this one, citing only `allowed` source kinds, within `budget`."""
    fields = _prompt_fields(product, subject, window, allowed, budget)
    context = f"\n\n{product.context}" if product.context else ""
    return PROMPT.format_map(fields | {"context": context})


def codex_prompt(
    product: Product,
    subject: str,
    window: tuple[datetime, datetime],
    allowed: Sequence[str],
    budget: Budget,
) -> str:
    """Put the reusable rules before the current assignment and its context."""
    fields = _prompt_fields(product, subject, window, allowed, budget)
    context = f"{product.context}\n\n" if product.context else ""
    return _CODEX_PROMPT.format_map(fields | {"context": context})


def _prompt_fields(
    product: Product,
    subject: str,
    window: tuple[datetime, datetime],
    allowed: Sequence[str],
    budget: Budget,
) -> dict[str, str | int]:
    since, cutoff = (format_instant(at) for at in window)
    return {
        "cutoff": cutoff,
        "searches": budget.searches,
        "fetches": budget.fetches,
        "task": product.task.format(subject=subject, since=since, cutoff=cutoff),
        "output": product.output,
        "kinds": "\n".join(f"  - {KIND_TEXT[kind]}" for kind in allowed),
        "nothing": NOTHING,
        "guide": product.guide,
        "no_figures": NO_FIGURES,
        "words": product.words,
        "template": template(product, subject, window[1]),
    }


def structure(product: Product, subject: str, text: str | None) -> tuple[str, ...]:
    """The problems with a written product's shape: missing, not keeping the template's
    title first and every heading in order, or a ticker feed without a readable flag."""
    if text is None or not text.strip():
        return (f"{product.output} {MISSING}",)
    found = [line.rstrip() for line in text.splitlines() if line.startswith("#")]
    wanted = product.headings(subject)
    if not found or found[0] != wanted[0]:
        return (f"{product.output} does not start with {wanted[0]!r}",)
    problems: list[str] = []
    position = 1
    for heading in wanted[1:]:
        try:
            position = found.index(heading, position) + 1
        except ValueError:
            problems.append(f"{product.output} lacks the heading {heading!r}, in order")
    if product.name == TICKER_FEED and not problems:
        flag = read_flag(sections(text))
        if isinstance(flag, str):
            problems.append(flag)
    return tuple(problems)


@dataclass(frozen=True)
class Flag:
    """A ticker feed's flag: whether the company file needs rewriting, and why."""

    update: bool
    reason: str | None

    def to_data(self) -> dict[str, object]:
        """As record data."""
        return {"update": self.update, "reason": self.reason}


def read_flag(found: Sequence[Section]) -> Flag | str:
    """The flag in a ticker feed's flag section, or what is wrong with it."""
    section = next((s for s in found if s.heading == FLAG_SECTION), None)
    lines = [line.strip() for line in section.lines if line.strip()] if section else []
    first = lines[0].lstrip("-* ").replace("**", "").replace("__", "") if lines else ""
    match = _FLAG.fullmatch(first.strip()) if lines else None
    if match is None:
        return f"the {FLAG_SECTION!r} section does not start with 'Update: yes' or 'Update: no'"
    if match.group(1).lower() == "no":
        return Flag(False, None)
    reason = match.group(2).strip()
    if not reason:
        return f"the {FLAG_SECTION!r} flag says yes but gives no reason"
    return Flag(True, reason)
