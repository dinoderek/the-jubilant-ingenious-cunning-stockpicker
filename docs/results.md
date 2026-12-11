# Results

> **Owns:** the results and entity tables in the SQLite index, what each column means, how `sp report` groups, filters and spreads them, and its research tables. **Not here:** the `sp report` commands and reading its output (`runbook.md`), the ledger's events and run IDs (`runs.md`), the filed records these tables read (`pipeline.md`, `research.md`, `review.md`).

## Tables

`results_index` in `src/stockpicker/report/results.py` yields a connection to the
index (`src/stockpicker/core/index.py`) with these tables built from its
`records`, so from the files alone and never from a source or a model. They are
dropped and rebuilt, in one transaction under the index lock, when
`results_meta` holds another `SCHEMA_VERSION` or other file sizes than the index
does now. A rebuild gives the same rows. Changing a table, or what a column
means, needs a new `SCHEMA_VERSION`. Its module docstring holds every column.

| Table | One row per | Holds |
| --- | --- | --- |
| `results` | run and tick | experiment, run, repeat, `mode` (`live` or `replay`), tick, instant, the universe, price set, research set and picker configuration IDs, `model_id`, `currency`, `value`, `return_since_start`, `tokens`, `status` |
| `universes` | universe ID | name, symbols, how many instants resolved to it |
| `price_sets` | price set ID | universe ID, instant, symbols, missing symbols |
| `research_sets` | research set ID | universe ID, instant, settings digest, withheld symbols, `gaps`, `rejected`, `dropped`, `tokens` |
| `pickers` | picker configuration ID | name, kind, whether a baseline, settings, portfolio rules |

## What a row means

- **Rows.** A tick has a row once it is decided or skipped; a tick waiting for
  its decision, and a run's start, have none. A skipped tick was served no
  package, so its IDs and value are null.
- **Value.** The run marked at the package's last closes, before trading, as
  the tick's `valuation` event holds it; null while a holding is unpriced.
  `return_since_start` is that against the run's starting cash.
- **Status.** `decided`: the picker decided, even to trade nothing. `held`: no
  decision because the tick was skipped, its window had passed, the usage limit
  was reached or the cutoff guard refused the model. `failed`: the picker's
  sessions crashed, timed out, hit a turn or tool limit or gave invalid orders.
- **Model.** The last model ID reported on the tick, or null when none was reported.
- **Tokens.** A row sums the available counts for its tick's picker sessions,
  including failed attempts. Claude reports fresh input, output, cache writes
  and reads separately. Codex input includes cache reads and any reported
  writes. The adapter subtracts reads and writes that match the observed
  input coverage to get fresh input. The detailed tokens table
  shows unreported counters as `-` and measured zero as `0`. Numeric totals
  sum only available counts, including an empty sum of zero. Research is shared
  by every run, so
  `research_sets.tokens` counts the sessions of the research outputs filed for
  its universe and instant, whatever research settings filed them, retries and
  reviews included; `rejected` counts the
  set's outputs rejected for losing too many items.
- **Run events** without a field the pipeline writes get defaults (picker =
  run ID, repeat 1, live); a field of the wrong type is a `LedgerError`.

## The report

`src/stockpicker/report/spread.py` groups the rows `--where` keeps by the `--by`
columns (`COLUMNS`; default `DEFAULT_BY`).

- **Groups** always split by `mode` and by role, so replay and live runs never
  share a row and baselines sit beside the pickers in their own rows.
- **A run's figure** in a group is the return of its latest priced row in it.
  The group shows the lowest, median and highest figure over its runs, which
  are the repeats of a picker configuration under the default grouping, and
  `runs` counts those with a priced row. Runs last priced at different instants
  are compared at those instants. Group by `instant` for the spread at each
  instant.
- **Where** `column=value`, `a,b` for either; each column once, all must match.
- **Details.** With neither option the report also shows each experiment's
  `equity` and `tokens` tables, which read run histories (`history.py`) and
  label replay runs in the heading.

## Research tables

With neither option, each experiment also shows the research behind its
packages (`src/stockpicker/report/research.py`), read from the filed research
outputs, not the index tables.

- **Which outputs:** every output filed for the resolved universe and instant a
  `package` event of one of the experiment's runs names, whatever research
  settings filed it. So experiments served the same ticks list the same
  research, and a feed of an earlier tick a package only looks back on is not
  listed.
- **`research`:** one row per researcher or reviewer session with its product,
  subject, round, searches, fetches and transcript pointer; then totals by
  product and purpose. Repeats served the same universe and instant share these
  rows. A dash marks an unavailable count or pointer.
- **`disagreements`:** one row per sampled item whose fetched page disagreed
  with its evidence (`review.md`, "Sample"): the evidence (`record`, or when it
  was verified), the verdict the page earned the item, its cited source and
  what differs. Its note counts the items sampled and the disagreements; with
  nothing sampled there is no table.

