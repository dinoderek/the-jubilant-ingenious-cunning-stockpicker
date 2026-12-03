# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

Each is a package under `src/stockpicker/`.

| Package | Responsibility |
| --- | --- |
| `core` | Shared types and the clock: a tick is a sequence number plus an as-of time |
| `data` | The market-data source interface, capture, and the "bars as of T" store |
| `ledger` | Append-only events, and the state and tick queries rebuilt from them |
| `broker` | Pure: turns target weights into fills, with costs and constraints |
| `pickers` | The picker interface, the Claude CLI picker and the baselines |
| `research` | Each tick's research set, and the researcher sessions that refresh it |
| `runner` | Orchestrates a tick for every active run, resumable per run and tick |
| `cli` | The `sp` command line |

## Layers

Imports run one way, lowest layer first, up to the command line, by the
layers in `scripts/import-rules.tsv` that the `imports` lane enforces. A lower
layer never knows what drives it.

## Binding decisions

- **Time is abstract.** No schema, identifier or interface is keyed by
  calendar date; cadence and ages are durations in config. A tick past its
  decision window is skipped, never backfilled, keeping its sequence number.
- **Point in time.** Every stored bar carries its event time and fetch time;
  a query as of T returns neither kind of time after T. Prices are stored raw
  with split and dividend records, adjusted on read.
- **Deterministic fills.** Orders fill at the tick's one price snapshot, in
  the same tick; prices have at most 8 decimal places. Weights are
  fractions of pre-trade value, costs included; breaking targets are rejected
  with a reason, never scaled.
- **The ledger is the record.** State at any tick is replayed from events.
- **Research is pushed.** The harness fixes each tick's research set; a
  picker cannot request research.
- **Experiments are directories.** `experiments/<name>/` holds one TOML config
  and its prompt; a new directory needs no code, and the config's fingerprint
  says which version a run used.
- **Data stays out of the repo.** It lives in `$STOCKPICKER_DATA` (default
  `~/stockpicker-data`) as append-only JSON Lines and CSV files, partitioned by
  fixed spans since the epoch, never by date; the SQLite index is rebuilt from
  them.
