"""The reviewer: the second step of research review, after the mechanical check.

A reviewer session is the researcher's lean launch (`stockpicker.pickers.session`)
with its own tools, `TOOLS`: web fetch and file tools only, past the cutoff guard,
in a fresh, empty workspace. Its whole task is the print prompt (`prompt`): the
items the mechanical check kept, numbered, each with its cited source and the
number of its URL's record, or null, and the records, each listed once: what
the research session's own web fetch of that URL was asked and returned
(`stockpicker.research.evidence`). It confirms each item's source: that
the page, or a filing's index, shows the cited publication date, at or before
the cutoff, and is the cited kind of source. It judges that on the record when
the record shows the date and the kind, and opens the page with web fetch only
when there is no record or it falls short. An item whose source an earlier review
confirmed (`stockpicker.research.verified`) is given as verified at that review's
instant, with no record: the reviewer does not check its source again.

A share of the items given a record or as verified is sampled
(`stockpicker.research.sample`). The reviewer opens a sampled item's page whatever
its evidence says, judges its source on that page alone, and says whether the page
agrees with the evidence on the publication date and kind. It flags wording that
could only come from after the cutoff. It writes `review.json`, one verdict per
item (`read_verdicts`):

    {"items": [{"id": 1, "source": "confirmed", "checked": "record", "verdict": "keep"},
               {"id": 2, "source": "unconfirmed", "checked": "fetch",
                "verdict": "drop", "reason": "<one sentence>"},
               {"id": 3, "source": "confirmed", "checked": "fetch", "verdict": "keep",
                "agreement": "disagrees", "difference": "<one sentence>"}]}

Every id appears exactly once. `source` says whether the source was confirmed,
whatever the wording; `checked` whether it was judged on the record alone, on a
page the reviewer opened, or taken as `verified`. Only an item given a record may
be judged on it, and only an item given as verified may be taken so, its source
`confirmed` (`Given`). A sampled item is checked by `fetch` and gives its
`agreement`, `agrees`, `disagrees` or `unknown`, a disagreement with what differs;
another item's is ignored. A drop gives a reason, and a kept item's source is
confirmed. An item whose page cannot be opened is dropped. `apply` removes the
flagged items from a checked product and records each as a drop. Each backend's
review version covers its prompt text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from stockpicker.core.config import CODEX
from stockpicker.core.timeutil import format_instant
from stockpicker.research.citations import Checked, Drop, Kept, Source
from stockpicker.research.evidence import Records, normalise
from stockpicker.research.products import KIND_TEXT
from stockpicker.research.sample import chosen
from stockpicker.research.verified import Verified

REVIEW_VERSION = 5
CODEX_REVIEW_VERSION = 6
REVIEWER = "reviewer"
"""The name of the reviewer's session settings in a universe's research settings."""
TOOLS = ("WebFetch", "Read", "Write")
OUTPUT = "review.json"
KEEP, DROP = "keep", "drop"
CONFIRMED, UNCONFIRMED = "confirmed", "unconfirmed"
RECORD, FETCH, VERIFIED = "record", "fetch", "verified"
AGREES, DISAGREES, UNKNOWN = "agrees", "disagrees", "unknown"
FLAGGED = "the reviewer flagged it: "
ITEMS_MARKER = "Items:"
RECORDS_MARKER = "Records:"
PRODUCT_MARKER = "Product: "
EDGAR_DOCUMENT = re.compile(r"sec\.gov(/Archives/edgar/data/[0-9]+/([0-9]{18}))/[^/?]+")

_TASK = """\
You are the reviewer of a stock-picking experiment's research. The cutoff is
{cutoff}: the research must be written as if it were that instant, from sources
published at or before it, and must never reflect anything that happened later.

{product}{title}

"""

_RULES = """\
Below are the records of the researcher's own web fetches, each with what the
researcher `asked` of a url and the `text` the fetch tool returned, written
from the page to answer it, then the items of that product. Each item has the
source it cites as `kind`, `published` (the publication date it claims) and
`url`; `record`: the number of its url's record, or null if it has none;
`verified`: the instant an earlier review confirmed this same url, date and kind,
or null; and `sample`: true if its page is to be opened again to check that
evidence. Check the source of every item whose `verified` is null, and of every
item whose `sample` is true:

1. The page shows its publication date, and that date is the cited date, at or
   before the cutoff. A filing's document often shows no date; its filing index
   then counts as showing it, on the filing date the index lists.
   For an SEC EDGAR document, `https://www.sec.gov/Archives/edgar/data/<cik>/<folder>/<file>`
   with an 18-digit folder `AAAAAAAAAABBCCCCCC`, the index is
   `https://www.sec.gov/Archives/edgar/data/<cik>/<folder>/AAAAAAAAAA-BB-CCCCCC-index.htm`.
2. The source is of the cited kind, one of:
{kinds}

Where `sample` is false, judge both on the item's record when its text shows the
page's publication date and enough of the page to tell its kind. A text that only
repeats a date or kind the question supplied does not show it. Only when its record
is null, or does not show them, open the cited page with web fetch, or a cited
filing's index, and judge on what the page shows; a page that cannot be opened or
shows no date fails. The source is `confirmed` if both hold, else `unconfirmed`.
Say how you checked it: `record` if on its record alone, `fetch` if you opened a
page.

An item whose `verified` is an instant and whose `sample` is false has its source
confirmed already: do not open its page or check its source again. Write its
source `confirmed`, checked `verified`, and judge only its wording.

An item whose `sample` is true checks the evidence it comes with. Whatever its
record or `verified` says, open its cited page with web fetch, or a cited filing's
index, and judge its source on what that shows now, alone: checked `fetch`, and
`unconfirmed` if the page cannot be opened or fails 1 or 2. Then compare what it
shows of the publication date and the kind with the item's evidence: what its
record's text states, or, for a `verified` item, that the page shows the cited
date and is of the cited kind. Say which as `agreement`:

- `agrees`: the page shows nothing different from what the evidence states.
- `disagrees`: the page shows another date or kind than the evidence states, or no
  date where the evidence states one. Add `difference`: one sentence saying what
  the evidence states and what the page shows.
- `unknown`: the page cannot be opened, or the record states neither a date nor a
  kind.

3. Then check the item's wording: it uses no hindsight, nothing that could
   only be known after the cutoff, such as a later outcome, a later event or a
   later price.

Keep an item only if its source is confirmed and its wording passes; drop any
other, and when in doubt, drop. Do not search the web, do not look at any page
the items do not cite but a cited filing's index, and do not rewrite an item.

Write the file `{output}` in the current directory, once, then stop. It is JSON
holding every item's id exactly once, in this shape, with a short reason for each
drop and an `agreement` for each item whose `sample` is true:

{{"items": [{{"id": 1, "source": "confirmed", "checked": "record", "verdict": "keep"}}, \
{{"id": 2, "source": "unconfirmed", "checked": "fetch", "verdict": "drop", "reason": "..."}}, \
{{"id": 3, "source": "confirmed", "checked": "verified", "verdict": "keep"}}, \
{{"id": 4, "source": "confirmed", "checked": "fetch", "verdict": "keep", "agreement": "agrees"}}, \
{{"id": 5, "source": "unconfirmed", "checked": "fetch", "verdict": "drop", "reason": "...", \
"agreement": "disagrees", "difference": "..."}}]}}

"""

_EVIDENCE = """\
{records_marker}
{records}

{marker}
{items}
"""

PROMPT = _TASK + _RULES + _EVIDENCE
_CODEX_PROMPT = _RULES + _TASK + _EVIDENCE


def prompt_version(backend: str) -> int:
    """The version of the prompt used by this reviewer backend."""
    return CODEX_REVIEW_VERSION if backend == CODEX else REVIEW_VERSION


@dataclass(frozen=True)
class Verdict:
    """The reviewer's verdict on one item: whether it is kept, with a reason if not;
    whether its source was confirmed; whether that was checked on the record, by a
    fetch, or taken as verified; and for a sampled item whether the page agrees with
    its evidence, with what differs if not."""

    keep: bool
    confirmed: bool
    checked: str
    reason: str | None = None
    agreement: str | None = None
    difference: str | None = None

    def to_data(self) -> dict[str, str | None]:
        """The source verdict, and a sampled item's agreement, as record data."""
        return {
            "source": CONFIRMED if self.confirmed else UNCONFIRMED,
            "checked": self.checked,
            "verdict": KEEP if self.keep else DROP,
            "agreement": self.agreement,
        }


@dataclass(frozen=True)
class Given:
    """What the reviewer is given of one item's source: the instant an earlier review
    confirmed it, if one did, else its URL's record, if it has one, and what that fetch
    was asked; and whether the item is sampled, its page to be opened anyway."""

    record: str | None = None
    asked: str = ""
    verified: datetime | None = None
    sampled: bool = False

    def allows(self, checked: str) -> bool:
        """Whether a verdict may say its source was checked so: a sampled item's only by a
        fetch; another's on a record only if it was given one, as verified only if it was
        given so, and by a fetch always."""
        if self.sampled:
            return checked == FETCH
        if checked == RECORD:
            return self.record is not None
        return checked == FETCH or self.verified is not None


def given(
    items: Sequence[Kept], records: Records, verified: Verified, one_in: int | None = None
) -> list[Given]:
    """What each item is given of its source, in item order: as verified if an earlier
    review confirmed it, else its record if it has one. Of the items given either, one
    in `one_in` is sampled; none if it is None."""
    found = []
    for kept in items:
        url, at = kept.source.url, verified.of(kept.source)
        one = Given(records.of(url), records.asked(url)) if at is None else Given(verified=at)
        evidenced = one.record is not None or one.verified is not None
        sampled = one_in is not None and evidenced and chosen(kept, one_in)
        found.append(replace(one, sampled=sampled))
    return found


def items_of(checked: Checked) -> list[Kept]:
    """The items the mechanical check kept, section by section, in order: the reviewer's
    ids are their positions here, counted from 1."""
    return [kept for _, items in checked.kept for kept in items]


def prompt(
    title: str,
    cutoff: datetime,
    allowed: Sequence[str],
    items: Sequence[Kept],
    givens: Sequence[Given],
) -> str:
    """The session's whole task: review `items` of the product titled `title`, cited
    against `allowed` source kinds, as of `cutoff`, each given as verified or pointing
    to its source's record, and marked if sampled, as `givens` says, each record listed
    once."""
    return PROMPT.format_map(_prompt_fields(title, cutoff, allowed, items, givens))


def codex_prompt(
    title: str,
    cutoff: datetime,
    allowed: Sequence[str],
    items: Sequence[Kept],
    givens: Sequence[Given],
) -> str:
    """Put the reusable rules before the current assignment and evidence."""
    return _CODEX_PROMPT.format_map(_prompt_fields(title, cutoff, allowed, items, givens))


def _prompt_fields(
    title: str,
    cutoff: datetime,
    allowed: Sequence[str],
    items: Sequence[Kept],
    givens: Sequence[Given],
) -> dict[str, str]:
    numbers: dict[str, int] = {}
    listed_records: list[dict[str, object]] = []
    listed: list[dict[str, object]] = []
    for number, (kept, one) in enumerate(zip(items, givens, strict=True), start=1):
        key = normalise(kept.source.url)
        if one.record is not None and key not in numbers:
            numbers[key] = len(numbers) + 1
            url, asked = kept.source.url, one.asked
            listed_records.append(
                {"record": numbers[key], "url": url, "asked": asked, "text": one.record}
            )
        item = {"id": number, "section": kept.item.section, "text": kept.item.text}
        verified = None if one.verified is None else format_instant(one.verified)
        record = None if one.record is None else numbers[key]
        evidence = {"record": record, "verified": verified, "sample": one.sampled}
        listed.append({**item, **kept.source.to_data(), **evidence})
    return {
        "cutoff": format_instant(cutoff),
        "product": PRODUCT_MARKER,
        "title": title,
        "kinds": "\n".join(f"   - {KIND_TEXT[kind]}" for kind in allowed),
        "output": OUTPUT,
        "records_marker": RECORDS_MARKER,
        "records": json.dumps(listed_records, indent=2, ensure_ascii=False),
        "marker": ITEMS_MARKER,
        "items": json.dumps(listed, indent=2, ensure_ascii=False),
    }


def read_verdicts(text: str | None, givens: Sequence[Given]) -> list[Verdict] | str:
    """The verdicts of a `review.json` over items that were each given what `givens`
    says, in item order, or what is wrong with it."""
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
        verdict = _verdict(row, givens)
        if isinstance(verdict, str):
            return verdict
        number, parsed = verdict
        if number in found:
            return f"{OUTPUT} judges item {number} twice"
        found[number] = parsed
    count = len(givens)
    missing = [n for n in range(1, count + 1) if n not in found]
    extra = sorted(n for n in found if not 1 <= n <= count)
    if missing or extra:
        return (
            f"{OUTPUT} must judge each of the items 1 to {count} once: {_mismatch(missing, extra)}"
        )
    verdicts = [found[n] for n in range(1, count + 1)]
    return _disallowed(verdicts, givens) or verdicts


def _disallowed(verdicts: Sequence[Verdict], givens: Sequence[Given]) -> str | None:
    """What is wrong with how the items' sources say they were checked, if anything."""
    judged = list(enumerate(zip(verdicts, givens, strict=True), start=1))
    unfetched = [n for n, (v, g) in judged if g.sampled and not g.allows(v.checked)]
    if unfetched:
        return f"{OUTPUT} judges sampled items {unfetched} without a fetch"
    for checked, what in ((RECORD, "on a record"), (VERIFIED, "as verified")):
        wrong = [n for n, (v, g) in judged if v.checked == checked and not g.allows(checked)]
        if wrong:
            return f"{OUTPUT} judges items {wrong} {what}, which they were not given"
    return None


def check(text: str | None, givens: Sequence[Given]) -> tuple[str, ...]:
    """The problems with a written `review.json`: none if it judges every item once."""
    verdicts = read_verdicts(text, givens)
    return (verdicts,) if isinstance(verdicts, str) else ()


def attest_fetches(
    items: Sequence[Kept], verdicts: Sequence[Verdict], fetched: Records
) -> list[Verdict]:
    """Require a successful source fetch for fetch-based confirmation or agreement."""
    found = []
    for item, original in zip(items, verdicts, strict=True):
        verdict = original
        if verdict.checked == FETCH and not _opened(item.source, fetched):
            verdict = replace(
                verdict,
                keep=False,
                confirmed=False,
                reason=verdict.reason or "the reviewer did not obtain evidence from this source",
                agreement=UNKNOWN if verdict.agreement is not None else None,
                difference=None,
            )
        found.append(verdict)
    return found


def _opened(source: Source, fetched: Records) -> bool:
    if fetched.of(source.url) is not None:
        return True
    if source.kind != "filing":
        return False
    match = EDGAR_DOCUMENT.fullmatch(normalise(source.url))
    if match is None:
        return False
    directory, number = match.groups()
    index = f"{number[:10]}-{number[10:12]}-{number[12:]}-index.htm"
    return fetched.of(f"https://www.sec.gov{directory}/{index}") is not None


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


def _verdict(row: object, givens: Sequence[Given]) -> tuple[int, Verdict] | str:
    """One row's item number and verdict, with its agreement if that item is sampled."""
    if not isinstance(row, dict):
        return f"{OUTPUT} has an item that is not an object"
    number = row.get("id")
    if not isinstance(number, int) or isinstance(number, bool):
        return f"{OUTPUT} has an item whose id is not a whole number: {number!r}"
    checks = _source(number, row)
    if isinstance(checks, str):
        return checks
    kept = _kept(number, row, *checks)
    if isinstance(kept, str) or not (1 <= number <= len(givens) and givens[number - 1].sampled):
        return kept if isinstance(kept, str) else (number, kept)
    agreed = _agreement(number, row)
    if isinstance(agreed, str):
        return agreed
    return number, replace(kept, agreement=agreed[0], difference=agreed[1])


def _kept(number: int, row: dict[Any, Any], confirmed: bool, checked: str) -> Verdict | str:
    """Whether an item is kept, and why not."""
    verdict, reason = row.get("verdict"), row.get("reason")
    if verdict == KEEP:
        if not confirmed:
            return f"{OUTPUT} keeps item {number} without confirming its source"
        return Verdict(True, confirmed, checked)
    if verdict != DROP:
        return f"{OUTPUT} item {number} has the verdict {verdict!r}, not {KEEP!r} or {DROP!r}"
    if not isinstance(reason, str) or not reason.strip():
        return f"{OUTPUT} drops item {number} without a reason"
    return Verdict(False, confirmed, checked, reason.strip())


def _agreement(number: int, row: dict[Any, Any]) -> tuple[str, str | None] | str:
    """A sampled item's agreement, and what differs if it disagrees."""
    agreement, difference = row.get("agreement"), row.get("difference")
    if not isinstance(agreement, str) or agreement not in (AGREES, DISAGREES, UNKNOWN):
        wanted = f"{AGREES!r}, {DISAGREES!r} or {UNKNOWN!r}"
        return f"{OUTPUT} sampled item {number} has the agreement {agreement!r}, not {wanted}"
    if agreement != DISAGREES:
        return agreement, None
    if not isinstance(difference, str) or not difference.strip():
        return f"{OUTPUT} says item {number} disagrees without the difference"
    return agreement, difference.strip()


def _source(number: int, row: dict[Any, Any]) -> tuple[bool, str] | str:
    """Whether an item's source was confirmed, and how it was checked."""
    source, checked = row.get("source"), row.get("checked")
    if source not in (CONFIRMED, UNCONFIRMED):
        wanted = f"{CONFIRMED!r} or {UNCONFIRMED!r}"
        return f"{OUTPUT} item {number} has the source {source!r}, not {wanted}"
    if not isinstance(checked, str) or checked not in (RECORD, FETCH, VERIFIED):
        wanted = f"{RECORD!r}, {FETCH!r} or {VERIFIED!r}"
        return f"{OUTPUT} item {number} was checked by {checked!r}, not {wanted}"
    if checked == VERIFIED and source != CONFIRMED:
        return f"{OUTPUT} takes item {number} as verified without confirming its source"
    return source == CONFIRMED, checked


def _mismatch(missing: Sequence[int], extra: Sequence[int]) -> str:
    parts = []
    if missing:
        parts.append(f"missing {missing}")
    if extra:
        parts.append(f"unknown {extra}")
    return ", ".join(parts)
