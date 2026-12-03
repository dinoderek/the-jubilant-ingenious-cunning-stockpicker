# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

| Package | Responsibility |
| --- | --- |
| `core` | Shared types, config and the clock |
| `data` | Market-data sources, capture, and the point-in-time store |
| `ledger` | Append-only events, and queries over them |
| `broker` | Pure: target weights to fills, with costs and constraints |
| `pickers` | The picker interface, the Claude CLI picker and the baselines |
| `research` | Each tick's research set, and its researcher sessions |
| `runner` | Creates runs, and runs their due ticks |
| `cli` | The `sp` command line |

## Layers

Imports run one way, by the layers in `scripts/import-rules.tsv`: a lower
layer never knows what drives it.

## Binding decisions

- **Time is abstract.** No schema, identifier or interface is keyed by
  calendar date; cadence and ages are durations in config. A tick past its
  decision window is skipped, never backfilled.
- **Point in time.** Every stored bar carries its event time and fetch time;
  a query as of T returns neither kind of time after T. Prices are stored raw
  with split and dividend records, adjusted on read.
- **Deterministic fills.** Orders fill at their tick's one price snapshot,
  taken when its capture finished; prices have at most 8
  decimal places. Weights are fractions of pre-trade value, costs included;
  breaking targets are rejected with a reason, never scaled.
- **The ledger is the record.** State is replayed from events; writes are
  idempotent per run, tick and step, so a repeated tick resumes, reusing its
  capture instant and decision.
- **One picker interface.** Every picker, baselines included, turns a
  briefing and the snapshot into target weights with reasons, and notes;
  kinds register themselves.
- **Pushed inputs, file tools only.** The harness fixes each tick's research
  set; pickers cannot request it. A Claude session gets only file tools,
  confined to a fresh workspace of copies: no shell, no web, no network.
- **Experiments are directories.** `experiments/<name>/` holds one TOML config
  and its prompt; a new one needs no code. Runs follow the current config;
  each decision records its fingerprint.
- **Data stays out of the repo,** in `$STOCKPICKER_DATA`, as append-only files
  partitioned by fixed spans since the epoch; the SQLite index is rebuilt
  from them.
