# Pipeline

> **Owns:** the pipeline's layouts, ID rules and invariants: universes, price sets, fill prices, earnings dates, packages and the collector, how each stage stores and reuses its output, and the cutoff guard. **Not here:** the research products, citations, the company file's bar and how research outputs are stored (`research.md`), the reviewer and research sets (`review.md`), runs (`runs.md`), the `sp` commands (`runbook.md`), where code goes (`project-structure.md`).

## Content IDs

Every pipeline stage names its stored output by `content_id` in
`src/stockpicker/core/ids.py`, and by nothing else: a readable name, a hyphen
and the first 8 hex digits of the SHA-256 of the content, such as
`starter-3f2a91c0`. Content given as an object is hashed as canonical JSON
(sorted keys, no spaces), so key order never changes an ID.

- **Reuse is by lookup.** A stage looks its output up by the inputs that key
  it before computing, and files it only if absent (`file_once` in
  `src/stockpicker/ledger/filed.py`, which checks again under the index
  lock). Never derive an ID to test whether work was done.
- **Saved answers win.** A record, once filed, is the answer for its inputs,
  even if a config it came from changes later.

## Universes

A universe is a directory `universes/<name>/` in the repo; its name is the
readable part of its IDs.

| File | Holds |
| --- | --- |
| `universe.toml` | `calendar`; `[cadence]`, one tick per session `before_open` the calendar's open, and its decision window; `[capture]`; the `collection_window`; `[research]` |
| `members.toml` | `valid_from`, and one `members` row per symbol: `symbol`, `joined`, and `left` once it has left |

Both load strictly: a missing required, unknown or mistyped key is a `ConfigError`
naming it.

- **Membership.** A symbol is in at T when `joined <= T < left`. An instant
  before `valid_from` is refused. To add a symbol, give it a `joined`
  instant after the last resolved tick, so it joins from the next one;
  instants already resolved keep their saved answer.
- **The cadence** is keyed by the calendar's open as an instant, so it
  follows daylight saving and late opens.
- **Research settings.** `[research.<product>]` sets a session's model,
  effort, timeout and retries for `market_feed`, `ticker_feed`,
  `company_file` and `reviewer`, a product's budget (`research.md`) and the
  reviewer's sample (`review.md`). `sources` lists the allowed kinds,
  `SOURCE_KINDS` in `src/stockpicker/universe/definition.py`. `feed_lookback`
  counts the earlier ticks whose feeds a research set serves besides its own. `ResearchSettings.digest` leaves out
  `concurrency`, which shapes no output.

## Resolved universes

The builder (`src/stockpicker/universe/builder.py`) answers which symbols
were in a universe at an instant, behind the `Builder` interface; the
membership file's builder is one implementation. The ID is `content_id` of
the name and the sorted symbols, so instants with the same members share it.

## Price sets and fill prices

A price set (`src/stockpicker/data/priceset.py`) is the prices a tick serves: the
latest `HISTORY_BARS` bars of each symbol whose session closed by the cutoff, the
resolved universe's instant, split-adjusted as of it, over the symbols the caller
passes; a past instant (below) ignores fetch time. Its ID is
`content_id` of the universe's name over the universe ID, the instant, the
symbols and the bars. A symbol with no bar is listed as missing. The record stores
what it served, so it is never refetched.

Fill prices (`src/stockpicker/data/fills.py`) hold the opening price of the first
session opening after the instant, as traded, per symbol, and list a symbol
without one. They are keyed by universe and instant, with no ID. Until
`SETTLE` after the open, a symbol may still be waiting for its print, so
nothing is saved while any lacks one (`PendingError`); after it, a gap is saved,
unless no symbol has an open. A failed fetch raises instead of reading as a gap.
A picker never reads them at the tick they serve.

Both are filed once and found by universe and instant before any work is done,
so a repeat writes nothing and a saved record wins over a changed store; a repeat
for other symbols than the saved record's is refused.

## Packages and the collector

`Collector` in `src/stockpicker/collector/collect.py` collects a universe's
package at a tick instant by one path for today and the past. Each record's
schema is in its module's docstring. A package
(`src/stockpicker/collector/package.py`) names the resolved universe, price set
and research set; its ID is `content_id` of the universe's name over theirs.
It is found by universe, instant and research settings' digest.

- **Held symbols.** Price sets and fill prices also cover every symbol an
  earlier price set did, so a dropped symbol stays valued and sellable,
  unresearched. An instant pricing a symbol a later price set lacks is refused.
- **The window.** Unless saved, an instant before now minus
  `collection_window` is refused, as is a future or off-cadence one.
- **Nothing frozen early.** A member lacking its last bar by the cutoff fails
  it, unless the source answered without it (a halt).
- **Past or current.** An instant is past once the session it fills in has
  opened: its price set ignores fetch time; fill prices come once settled.
  The current one counts only bars fetched by the cutoff, so capture members
  and held symbols before it; its fill prices are `NotYet` until they can be
  saved, when `Collector.fills` collects them.

## Earnings dates

`src/stockpicker/data/earnings.py` files each symbol's earnings dates as the
source lists them today, only when they changed. `earnings_as_of` never returns
one after the instant, and `None` for a symbol never fetched; they only judge
whether a company file covers the latest reported quarter.

## Cutoff guard

Every Claude session runs through `run_session` in
`src/stockpicker/pickers/session.py`, which takes a guard; picker,
researcher and reviewer sessions pass `CutoffGuard` from
`src/stockpicker/pickers/cutoff.py`, at the session's tick instant. The
guard reads the exact model ID from the CLI's `system` init event, which
comes before the model is called. The session is paused from when that line
is read until the guard decides; a refusal kills it whenever it lands. The config's alias is never looked up.

- **The table** is `src/stockpicker/pickers/models.toml`: each exact model
  ID with its published cutoff month and the page that publishes it, and the
  `margin`. A month ends when the next one starts. A model a config starts
  using needs a row, with its source, before its sessions run.
- **The rule.** A session is refused when its ID is not in the table, when
  the tick instant is not later than the cutoff month's end plus the margin,
  or when the model claims a later cutoff month than the table's. An earlier
  or equal claim is ignored.
- **The claim** is the model's own answer, asked once per model ID by its
  exact ID in a session with no tools, and cached in the data directory's
  claims. A failed question, or an answer with no `YYYY-MM` in it,
  refuses the session, and the tick's other researcher sessions of that
  model unasked; it is not cached, so the next tick asks again.
- **A refusal is final for the tick.** The picker holds,
  or the research job fails, with a reason naming the model ID, its cutoff
  and the instant, and nothing the session wrote is used. Each recorded
  session carries the `model` it reported.
