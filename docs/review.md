# Research review and research sets

> **Owns:** the review every research output goes through, a rejected output, and the research set. **Not here:** the products, the citation rule, the mechanical check and how outputs are stored (`research.md`), universes and research settings (`pipeline.md`), where code goes (`project-structure.md`).

## Review

`collect_products` reviews each output in two steps, in
`src/stockpicker/research/collect.py`:

1. **The mechanical check** drops every item without an allowed, dated source
   (`research.md`, "Citation rule").
2. **The reviewer** (`src/stockpicker/research/review.py`) is a fresh session of
   the researcher's lean launch with web fetch and file tools only, in an empty
   workspace, past the cutoff guard at the cutoff; `[research.reviewer]` sets
   its model, effort, timeout, retries and sample. It is given the items that
   passed, each with its source's record or as verified, some sampled (all
   below). It keeps an item only if its source is confirmed: the page shows
   the cited date (a filing's may be shown by its filing index, the one other
   page it may open), at or before the cutoff, and is the cited kind of
   source; and the wording uses no hindsight. A page it cannot open or date
   drops the item. It writes `review.json`, one verdict per item: the source
   `confirmed` or not, checked on the `record`, by a `fetch`, or taken as
   `verified`, and keep or drop, a drop with a reason. A file that does not
   judge every item once, keeps an unconfirmed source, claims a record or
   verification an item was not given, or does not answer its sample is tried
   again like any researcher output. `REVIEW_VERSION` versions the prompt;
   change it with its text.

A flagged item is a drop, recorded after the mechanical drops as `the reviewer
flagged it: <reason>`. A product with nothing left after the mechanical check
goes to no reviewer.

- **Rounds.** A round that loses more than half the items the researcher wrote,
  to both steps together, is retried once: a fresh researcher session, checked
  and reviewed again. Losing more than half again records the output as
  `rejected`: its drops and why are kept, no item is served, and a rejected
  company file is never the current one.
- **A rejected output does not block the package.** Every picker sees the same
  gap, and a rejected ticker feed gives its company file no flag.
- **A reviewer with no usable verdict** fails the output: `failed`, or
  `refused` if the guard refused it. The usage limit files nothing, as for the
  researcher's.
- **The key** holds the reviewer's model, effort and sample, and
  `REVIEW_VERSION`, so another reviewer reviews again.

## Recorded evidence

The reviewer judges a source on what the research session already fetched,
and fetches only when that falls short, or the item is sampled.

- **The record** is the fetch tool's own result for a URL, read from the
  events of the session that wrote the reviewed product, never text the
  researcher wrote (`src/stockpicker/research/evidence.py`): the last
  successful fetch of each URL, capped in length, kept with what the fetch was
  asked. A URL whose every fetch failed has none.
- **Matching.** A cited URL finds the record of a fetched one that names the
  same page: scheme, host case, `www.`, a default port, a trailing slash and a
  fragment are ignored; path and query are not.
- **When it fetches.** An item with no record, or whose record does not show
  the cited date and kind, has its cited page opened, or a filing's index. A
  record that only repeats a date or kind its question supplied does not show
  it. Every rule above holds whichever evidence it judged on.
- **Kept on the output:** the last round's records and the reviewer's verdict
  on each item, with the instant it was verified at, if it was; and per round
  how many items had a record, were given as verified or sampled, were judged
  on a record, or were fetched.

## Verified sources

A source an earlier review confirmed is not checked again, unless sampled
(`src/stockpicker/research/verified.py`). Its item is given as verified at the
earliest instant one did, with no record; the reviewer judges only its
wording, and writes it `confirmed`, checked `verified`. It may still fetch it,
but never judges it on a record.

- **A match** is the same page, as records match, the same cited date as
  written and the same kind, confirmed on a record or by a fetch, whatever
  the item's wording verdict.
- **Same reviewer settings:** the same universe's reviews under the same
  `REVIEW_VERSION`, reviewer model and effort, whatever their sample.
- **Which reviews count:** those at earlier instants, and at this instant
  those of the products of an earlier stage: the feeds', for a company file.
  Never another product of the same stage, so no review depends on another's
  timing and a replay is repeatable.

## Sample

Some evidence is fetched anyway
(`src/stockpicker/research/sample.py`).

- **Which items:** one in `sample_one_in` (`[research.reviewer]`, 5 if left
  out) of those given a record or as verified, chosen by each item's text and
  source, so a replay samples the same ones.
- **The fresh fetch wins.** The reviewer opens a sampled item's page whatever
  its evidence says, judges the source on that page alone, and says whether it
  agrees with the evidence on the date and kind: `agrees`, `disagrees` with
  what differs, or `unknown` if the page cannot be opened or the record states
  neither.
- **A disagreement** is recorded on the output, whichever round found it, with
  the record or verification it contradicts; `sp report` lists it
  (`results.md`). It revokes no earlier confirmation.

## Research sets

`build_research_set` in `src/stockpicker/research/researchset.py` saves what
every picker at an instant is served, in the data directory's research-set files; its schema is in the
module's docstring.

- **Holds** the instant's market feed and ticker feeds, those of the earlier
  ticks the caller names, up to `feed_lookback` of them, and each symbol's
  current company file (`research.md`, "Storage and reuse"). The caller takes
  the earlier ticks' instants, newest first, from the universe's cadence, so a
  set never depends on which ticks were collected. A feed of any covered tick, this one
  included, is the newest saved one for that instant, whatever settings wrote it.
- **Universe symbols only.** A dropped symbol a run still holds gets prices
  and no research.
- **Withheld.** A symbol none of whose company files has met the bar
  (`met_bar` in `src/stockpicker/research/outputs.py`) is listed in `withheld`,
  and none of its research is served until one has. From then on its newest
  file is served, even one below the bar, until it is rewritten.
- **Gaps and drops.** Every output with nothing to serve, whether `failed`,
  `refused`, `rejected` or never filed, is a gap with its reason, a company
  file written at the instant included, naming its output so its drops can be read.
  Every item dropped from an output
  served is recorded.
- **The ID** is `content_id` of the universe's name over the universe ID, the
  instant, the research settings' digest and what is served. A set is found by
  universe, instant and settings digest before anything is computed, and
  saved sets win: later outputs or another list of earlier ticks change none.
