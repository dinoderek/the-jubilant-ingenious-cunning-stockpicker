# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

| Package | Responsibility |
| --- | --- |
| `core` | Types, config and the clock |
| `data` | Market-data sources, capture, and the point-in-time store |
| `ledger` | Append-only events and queries over them |
| `broker` | Pure: target weights to fills, with costs and constraints |
| `pickers` | Picker interface, model sessions and baselines |
| `research` | Research products, review and research sets |
| `universe` | Universes, resolved by instant |
| `collector` | Packages per universe and tick |
| `runner` | Creates runs and ticks them |
| `report` | Results tables and spreads, equity, tokens, research |
| `cli` | The `sp` commands |

## Layers

Imports run one way, by the layers in `scripts/import-rules.tsv`: a lower
layer never knows what drives it.

## Binding decisions

- **Time is abstract.** Nothing is keyed by calendar date; cadence and ages
  are durations. A live tick past its window is skipped, never
  backfilled; a replay run walks saved packages in order.
- **Point in time.** Every stored bar carries its event and fetch times; a
  query as of T returns neither after T. Prices are stored raw with split and
  dividend records, adjusted on read.
- **Deterministic fills.** Orders fill at the tick's saved opens, to 8
  decimals. Weights are fractions of pre-trade value, costs
  included; breaking targets are rejected with a reason, not scaled.
- **The ledger is the record.** State is replayed from events; writes are
  idempotent per run, tick and step, so a repeated tick resumes.
- **One picker interface.** Every picker, baselines included, turns a
  briefing, prices and research into weighted orders and notes.
- **Pushed research.** Each universe tick has one package of prices and
  reviewed research, served alike to every run; none can ask for more.
- **Lean sessions.** Pickers get workspace file tools. Researchers search,
  fetch and write. Reviewers fetch, read and write. Session adapters share
  outcomes, token counts and tool evidence. Use only admitted, completed output.
- **Experiments are directories.** `experiments/<name>/` names a universe,
  picker configurations and baselines. Runs are keyed by configuration content ID.
- **Data stays out of the repo,** in `$STOCKPICKER_DATA`: append-only
  time-partitioned files and a rebuildable SQLite index.
