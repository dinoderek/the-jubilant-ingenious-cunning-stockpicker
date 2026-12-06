# Pipeline

> **Owns:** the pipeline's layouts, ID rules and invariants: universes, and how each stage stores and reuses its output. **Not here:** the `sp` commands (`runbook.md`), where code goes (`project-structure.md`).

## Content IDs

Every stored input of the pipeline is named by `content_id` in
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
  `feed_lookback` counts ticks. Their digest
  (`ResearchSettings.digest`) keys research sets.

## Resolved universes

The builder (`src/stockpicker/universe/builder.py`) answers which symbols
were in a universe at an instant, behind the `Builder` interface; the
membership file's builder is one implementation. Each answer is one JSON
line in `universes/` in the data directory, filed in the partition of its
instant:

| Field | Value |
| --- | --- |
| `schema` | 1 |
| `universe` | the universe's name |
| `instant` | the instant resolved |
| `id` | `content_id` of the name and the sorted symbols |
| `symbols` | the members, sorted |

A lookup by universe and instant reads only that partition. The ID depends
on the members alone, so instants with the same members share it.
