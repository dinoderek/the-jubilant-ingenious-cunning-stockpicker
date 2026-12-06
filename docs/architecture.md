# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

| Package | Responsibility |
| --- | --- |
| `core` | Types, config and the clock |
| `data` | Market-data sources, capture, and the point-in-time store |
| `ledger` | Append-only events and queries over them |
| `broker` | Pure: target weights to fills, with costs and constraints |
| `pickers` | Picker interface, Claude picker and baselines |
| `research` | Research sets and researcher sessions |
| `universe` | Universes, resolved by instant |
| `runner` | Creates runs and ticks them |
| `report` | Equity and token use, from the ledger alone |
| `cli` | The `sp` commands |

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
  fixed when its capture finished, to at most 8 decimal places. Weights are
  fractions of pre-trade value, costs included; breaking targets are
  rejected with a reason, never scaled.
- **The ledger is the record.** State is replayed from events; writes are
  idempotent per run, tick and step, so a repeated tick resumes, reusing
  what it recorded.
- **One picker interface.** Every picker, baselines included, turns a
  briefing, snapshot and research into weighted orders and notes.
- **Pushed research.** Each tick fixes one research set per experiment: the
  latest immutable dossier on the market and each symbol, regenerated past
  its maximum age. Pickers cannot request it.
- **Lean sessions.** A picker session gets only file tools in a fresh
  workspace of copies; a researcher's, only web search, web fetch and file
  writing.
- **Experiments are directories.** `experiments/<name>/` holds a TOML config
  and its prompt; no code. Runs follow the current config; each decision
  records its fingerprint.
- **Data stays out of the repo,** in `$STOCKPICKER_DATA`: append-only
  time-partitioned files and a rebuildable SQLite index.
