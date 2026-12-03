# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

| Package | Responsibility |
| --- | --- |
| `core` | Shared types, config and the clock |
| `data` | Market-data sources, capture, and the point-in-time store |
| `ledger` | Append-only events, and queries over them |
| `broker` | Pure: target weights to fills, with costs and constraints |
| `pickers` | The picker interface, Claude CLI picker and baselines |
| `research` | Each tick's research set and researcher sessions |
| `runner` | Creates runs, and runs their due ticks |
| `cli` | The `sp` command line |

## Layers

Imports run one way, by the layers in `scripts/import-rules.tsv`: a lower
layer never knows what drives it.

## Binding decisions

- **Time is abstract.** Nothing is keyed by calendar date; cadence and ages
  are durations in config. A tick past its decision window is skipped, never
  backfilled.
- **Point in time.** Every stored bar carries its event and fetch times; a
  query as of T returns neither after T. Prices are stored raw with split and
  dividend records, adjusted on read.
- **Deterministic fills.** Orders fill at their tick's one price snapshot,
  taken when its capture finished, with at most 8 decimal places. Weights are
  fractions of pre-trade value, costs included; breaking targets are
  rejected with a reason, never scaled.
- **The ledger is the record.** State is replayed from events; writes are
  idempotent per run, tick and step, so a repeated tick resumes, reusing its
  capture, research set and decision.
- **One picker interface.** Every picker, baselines included, turns a
  briefing, snapshot and research into weighted orders and notes.
- **Pushed research.** Each tick fixes one research set per experiment: a
  fresh market overview and each symbol's latest immutable dossier,
  regenerated past its maximum age. Pickers cannot request it.
- **Lean sessions.** A picker session gets only file tools, in a fresh
  workspace of copies: no shell, web or network. A researcher's gets
  only web search, web fetch and file writing.
- **Experiments are directories.** `experiments/<name>/` holds a TOML config
  and its prompt; no code. Each decision records the config's fingerprint.
- **Data stays out of the repo,** in `$STOCKPICKER_DATA`: append-only files
  partitioned by fixed spans since the epoch, indexed by a rebuildable SQLite
  file.
