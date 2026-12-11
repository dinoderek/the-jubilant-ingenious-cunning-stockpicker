# Research products

> **Owns:** the three research products, their research budgets, the citation rule, the company file's minimum bar and rewrite triggers, and how research outputs are stored and reused. **Not here:** universes, research settings and the cutoff guard (`pipeline.md`), the reviewer and research sets (`review.md`), where code goes (`project-structure.md`).

## Products

`collect_products` in `src/stockpicker/research/collect.py` runs at a
resolved universe's instant, the tick's cutoff:

| Product | Sessions | Holds |
| --- | --- | --- |
| Market feed | One per tick | Dated items since the previous cutoff: indices, rates, macro releases, sector moves, events today |
| Ticker feed | One per symbol per tick | Dated news since the previous cutoff, or `Nothing material.`; ends with the update flag |
| Company file | One per symbol, only when triggered | The standing deep dive, in the bar's six sections; each version immutable |

The feeds run first, `concurrency` at a time; the company files follow,
because a ticker feed's flag triggers them. Each product's prompt, template
and sections are in `src/stockpicker/research/products.py`. Update the
versions for the backends whose rendered prompt or template changes.

- **Fresh sessions.** A feed session sees no earlier feed; a company-file
  session does not see the previous version. Each is a researcher session
  with search, fetch and file writing, past the cutoff guard. Codex searches
  the public web through Bing and fetches bounded HTML or text from public
  HTTP(S) addresses. The fetch includes the resolved URL and page text.
- **No figures from the web.** Every prompt forbids share prices, index
  levels, price moves, market values, valuation multiples and price
  targets; pickers get prices from the price set.
- **Headed by its instant.** A served product opens with the cutoff it was
  assembled for (`Output.render`), so a picker sees its age.
- **The update flag** is the ticker feed's last section: one line,
  `Update: yes. <why>` or `Update: no.`. A feed without a readable flag
  fails its structure check and is retried.

## Budgets

Each product's `[research.<product>]` settings set `max_searches`,
`max_fetches` and `max_turns`; the reviewer has none.

- **The prompt states the budget,** a soft one: a session over it still
  files its output. It asks every web fetch for the page's publication date,
  publisher and the passage used. Claude's fetch answers the request. Codex
  receives bounded page text and extracts those details from it.
- **The turn limit** caps Claude turns or Codex model responses. A stopped
  session is a failed attempt, retried like a crash.
- **Counts.** Every session of an output, researcher's and reviewer's,
  records the web searches and fetches it made in the output's session
  summary. Failed calls count once each.

## Citation rule

Every item (a bullet, a table row or a paragraph) ends with its source:
`[source: <kind> <date> <url>]`. The kind is one the universe's `sources`
allows, drawn from `SOURCE_KINDS` in `src/stockpicker/universe/definition.py`.
The date is the publication date shown on the source,
`YYYY-MM-DD`, or `YYYY-MM-DDTHH:MMZ` in UTC. A date alone counts as the end
of its UTC day, so a source from the cutoff's own day needs its time.

The mechanical check (`src/stockpicker/research/citations.py`), the first step of
review (`review.md`), drops an item
with no source, or with any tag that has no URL, no kind, a disallowed kind,
no date, or a date after the cutoff, and records each drop with its reason;
a passing tag never rescues a failing one. The kept items stay exactly as
written.

## Company file minimum bar

A file meets the bar when each section cites a kept source within its
limit, judged at the file's own instant, so a file never expires by age:

| Section | Newest source no older than |
| --- | --- |
| Business profile | 400 days |
| Latest quarter | 120 days, and the day of the latest earnings date at or before the file |
| Balance sheet and capital return | The same |
| Coming events | The same: no older than the latest report |
| Standing debates | No limit |
| Material events since the last quarter | No limit; may hold `Nothing material.` |

Judged at a tick, a file assembled before the symbol's latest earnings date
at or before the cutoff (Yahoo's, from `earnings_as_of`) is below the bar. A
symbol whose earnings dates were never fetched is judged on its sections.

A ticker-feed session of a symbol with a company file is given the newest
one assembled strictly before the cutoff: its instant and its "Material
events since the last quarter" section as served (`covering` in
`src/stockpicker/research/products.py`). It flags only material news
published after that instant or not covered in the file; a story the file
already covers is `Update: no.`, unless it has a new development since. The
feed's record names the file given. A symbol with no file flags on the news
alone.

A file is rewritten when the symbol has none, its ticker feed flags it, or
the current one is below the bar; otherwise the current version is served
until a newer one supersedes it. A rewrite on the flag is told the flag's
reason (`flagged`): if its sources bear the news out, results and guidance go
under "Latest quarter", which the next feed is told covers them, and any other
news under "Material events since the last quarter", which it is shown. A new file is saved even below the bar, with why, and is
rewritten at the next tick. A symbol is withheld from pickers until one of its
files has met the bar.

## Storage and reuse

Each output is one record in the data directory's research files, filed in the
partition of its instant; the schema is in
`src/stockpicker/research/outputs.py`. It holds the text as written, the
kept items with their sources, the drops, each round's tally, the fetch
results, source verdicts and sample disagreements of review (`review.md`), and
a ticker feed's flag or a company file's trigger and bar.

- **Keyed** by universe, instant, the window's start (the previous cutoff),
  product, subject, prompt version, backend, model, effort, budget, allowed
  kinds and reviewer identity and sample (`review.md`). The output settings
  store each non-Claude backend as `provider`. An omitted provider and
  explicit `claude` match the same key. A repeat with the same key runs no
  session.
- **A failed, refused or rejected output is recorded,** so it is not run again at
  that instant. A product the usage limit stopped, before its first session, in
  one, or before a retry it had left, files no output, so a later collection
  runs it; its session transcripts are kept.
- **The current company file** as of an instant is the newest saved version
  assembled at or before it, whatever settings wrote it.
