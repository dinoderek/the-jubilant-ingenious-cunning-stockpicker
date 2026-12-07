"""The reviewer: the second step of research review, after the mechanical check.

A reviewer session is the researcher's lean launch (`stockpicker.pickers.session`)
with its own tools, `TOOLS`: web fetch and file tools only, past the cutoff guard,
in a fresh, empty workspace. Its whole task is the print prompt (`prompt`): the
items the mechanical check kept, numbered, each with its cited source. It opens
every cited page, confirms that the page, or a filing's index, shows the cited
publication date, at or before the cutoff, and is the cited kind of source, and flags wording that
could only come from after the cutoff. It writes `review.json`, one verdict per
item (`read_verdicts`):

    {"items": [{"id": 1, "verdict": "keep"},
               {"id": 2, "verdict": "drop", "reason": "<one sentence>"}]}

Every id appears exactly once, and a drop gives a reason. An item whose page cannot
be opened is dropped. `apply` removes the flagged items from a checked product and
records each as a drop. `REVIEW_VERSION` versions the prompt; change it with its text.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from stockpicker.core.timeutil import format_instant
from stockpicker.research.citations import Checked, Drop, Kept
from stockpicker.research.products import KIND_TEXT

REVIEW_VERSION = 2
REVIEWER = "reviewer"
"""The name of the reviewer's session settings in a universe's research settings."""
TOOLS = ("WebFetch", "Read", "Write")
OUTPUT = "review.json"
KEEP, DROP = "keep", "drop"
FLAGGED = "the reviewer flagged it: "
ITEMS_MARKER = "Items:"
PRODUCT_MARKER = "Product: "

PROMPT = """\
You are the reviewer of a stock-picking experiment's research. The cutoff is
{cutoff}: the research must be written as if it were that instant, from sources
published at or before it, and must never reflect anything that happened later.

{product}{title}

Below are the items of that product, each with the source it cites as `kind`,
`published` (the publication date it claims) and `url`. For every item, open
its cited page with web fetch, then check:

1. The page opens and shows its publication date, and that date is the cited
   date, at or before the cutoff. A filing's document often shows no date; its
   filing index then counts as showing it, on the filing date the index lists.
   For an SEC EDGAR document, `https://www.sec.gov/Archives/edgar/data/<cik>/<folder>/<file>`
   with an 18-digit folder `AAAAAAAAAABBCCCCCC`, the index is
   `https://www.sec.gov/Archives/edgar/data/<cik>/<folder>/AAAAAAAAAA-BB-CCCCCC-index.htm`.
2. The source is of the cited kind, one of:
{kinds}
3. The item's wording uses no hindsight: nothing that could only be known
   after the cutoff, such as a later outcome, a later event or a later price.

Keep an item only if all three hold. Drop one that fails any, or whose page
cannot be opened or shows no date: when in doubt, drop. Do not search the web,
do not look at any page the items do not cite but a cited filing's index, and do
not rewrite an item.

Write the file `{output}` in the current directory, once, then stop. It is JSON
holding every item's id exactly once, in this shape, with a short reason for each
drop:

{{"items": [{{"id": 1, "verdict": "keep"}}, {{"id": 2, "verdict": "drop", "reason": "..."}}]}}

{marker}
{items}
"""


@dataclass(frozen=True)
class Verdict:
    """The reviewer's verdict on one item: kept, or dropped with a reason."""

    keep: bool
    reason: str | None = None


def items_of(checked: Checked) -> list[Kept]:
    """The items the mechanical check kept, section by section, in order: the reviewer's
    ids are their positions here, counted from 1."""
    return [kept for _, items in checked.kept for kept in items]


def prompt(title: str, cutoff: datetime, allowed: Sequence[str], items: Sequence[Kept]) -> str:
    """The session's whole task: review `items` of the product titled `title`, cited
    against `allowed` source kinds, as of `cutoff`."""
    listed = [
        {
            "id": number,
            "section": kept.item.section,
            "text": kept.item.text,
            **kept.source.to_data(),
        }
        for number, kept in enumerate(items, start=1)
    ]
    return PROMPT.format(
        cutoff=format_instant(cutoff),
        product=PRODUCT_MARKER,
        title=title,
        kinds="\n".join(f"   - {KIND_TEXT[kind]}" for kind in allowed),
        output=OUTPUT,
        marker=ITEMS_MARKER,
        items=json.dumps(listed, indent=2),
    )


def read_verdicts(text: str | None, count: int) -> list[Verdict] | str:
    """The verdicts of a `review.json` over `count` items, in item order, or what is wrong
    with it."""
    if text is None or not text.strip():
        return f"{OUTPUT} is missing or not UTF-8 text"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        return f"{OUTPUT} is not valid JSON: {error}"
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return f'{OUTPUT} is not an object with an "items" list'
    found: dict[int, Verdict] = {}
    for row in rows:
        verdict = _verdict(row)
        if isinstance(verdict, str):
            return verdict
        number, parsed = verdict
        if number in found:
            return f"{OUTPUT} judges item {number} twice"
        found[number] = parsed
    missing = [n for n in range(1, count + 1) if n not in found]
    extra = sorted(n for n in found if not 1 <= n <= count)
    if missing or extra:
        return (
            f"{OUTPUT} must judge each of the items 1 to {count} once: {_mismatch(missing, extra)}"
        )
    return [found[n] for n in range(1, count + 1)]


def check(text: str | None, count: int) -> tuple[str, ...]:
    """The problems with a written `review.json`: none if it judges every item once."""
    verdicts = read_verdicts(text, count)
    return (verdicts,) if isinstance(verdicts, str) else ()


def apply(checked: Checked, verdicts: Sequence[Verdict]) -> Checked:
    """The product without the items the reviewer flagged, each recorded as a drop after
    the mechanical check's, in item order."""
    flagged = iter(verdicts)
    kept = []
    drops = list(checked.drops)
    for heading, items in checked.kept:
        passed = []
        for one in items:
            verdict = next(flagged)
            if verdict.keep:
                passed.append(one)
            else:
                drops.append(Drop(one.item, FLAGGED + (verdict.reason or "")))
        kept.append((heading, tuple(passed)))
    return Checked(tuple(kept), tuple(drops))


def _verdict(row: object) -> tuple[int, Verdict] | str:
    if not isinstance(row, dict):
        return f"{OUTPUT} has an item that is not an object"
    number, verdict, reason = row.get("id"), row.get("verdict"), row.get("reason")
    if not isinstance(number, int) or isinstance(number, bool):
        return f"{OUTPUT} has an item whose id is not a whole number: {number!r}"
    if verdict == KEEP:
        return number, Verdict(True)
    if verdict != DROP:
        return f"{OUTPUT} item {number} has the verdict {verdict!r}, not {KEEP!r} or {DROP!r}"
    if not isinstance(reason, str) or not reason.strip():
        return f"{OUTPUT} drops item {number} without a reason"
    return number, Verdict(False, reason.strip())


def _mismatch(missing: Sequence[int], extra: Sequence[int]) -> str:
    parts = []
    if missing:
        parts.append(f"missing {missing}")
    if extra:
        parts.append(f"unknown {extra}")
    return ", ".join(parts)
