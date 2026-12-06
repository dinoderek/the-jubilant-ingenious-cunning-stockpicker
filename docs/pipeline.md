# Pipeline

> **Owns:** the pipeline's layouts, ID rules and invariants: universes, how each stage stores and reuses its output, and the cutoff guard. **Not here:** the `sp` commands (`runbook.md`), where code goes (`project-structure.md`).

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

Both load strictly: a missing, unknown or mistyped key is a `ConfigError`
naming it.

- **Membership.** A symbol is in at T when `joined <= T < left`. An instant
  before `valid_from` is refused. To add a symbol, give it a `joined`
  instant after the last resolved tick, so it joins from the next one;
  instants already resolved keep their saved answer.
- **The cadence** is keyed by the calendar's open as an instant, so it
  follows daylight saving and late opens.
- **Research settings.** `[research.<product>]` sets a session's model,
  effort, timeout and retries for `market_feed`, `ticker_feed`,
  `company_file` and `reviewer`. `sources` lists the allowed kinds:
  `filing` (company filings), `company` (company press releases and
  investor pages) and `news` (news articles that show a publication date).
  `feed_lookback` counts ticks. `ResearchSettings.digest` digests the
  settings that shape research output, so `concurrency` is left out.

## Resolved universes

The builder (`src/stockpicker/universe/builder.py`) answers which symbols
were in a universe at an instant, behind the `Builder` interface; the
membership file's builder is one implementation. Each answer is one JSON
line in `universes/` in the data directory, filed in the partition of its
instant; its schema is in the builder's docstring.

A lookup by universe and instant reads only that partition. The ID is
`content_id` of the name and the sorted symbols, so instants with the same
members share it.

## Cutoff guard

Every Claude session, picker, researcher or reviewer, runs through
`run_session` in `src/stockpicker/pickers/session.py`, which takes a guard;
picker and researcher sessions pass `CutoffGuard` from
`src/stockpicker/pickers/cutoff.py`, at the session's tick instant. The
guard reads the exact model ID from the CLI's `system` init event, which
comes before the model is called. The session is paused from when that line
is read until the guard decides; a refusal kills it, and nothing it wrote is
used, whenever the refusal lands. The config's alias is never looked up.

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
- **A refusal is final for the tick.** It is not retried; the picker holds,
  or the research job fails, with a reason naming the model ID, its cutoff
  and the instant, and nothing the session wrote is used. Each recorded
  session carries the `model` it reported.
