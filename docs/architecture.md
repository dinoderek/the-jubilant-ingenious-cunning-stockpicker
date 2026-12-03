# Architecture

> **Owns:** the components, the layers and the binding decisions. **Not here:** the layer rules themselves (`scripts/import-rules.tsv`), where files go (`project-structure.md`).

## Components

Each is a package under `src/stockpicker/`.

| Package | Responsibility |
| --- | --- |
| `core` | Shared types and the clock: a tick is a sequence number plus an as-of time |
| `data` | The market-data source interface, capture, and the "bars as of T" store |
| `ledger` | Append-only events, and the state and tick queries rebuilt from them |
| `broker` | Turns target weights into fills at the tick's price snapshot, with costs and constraints |
| `pickers` | The picker interface, the Claude CLI picker and the baselines |
| `research` | Each tick's research set, and the researcher sessions that refresh it |
| `runner` | Orchestrates a tick for every active run, resumable per run and tick |
| `cli` | The `sp` command line |

## Layers

Imports run one way: `core`, then `data`, `ledger` and `broker`, then
`pickers` and `research`, then `runner`, then `cli`. A lower layer never knows
what drives it, so each can be tested with fakes of the layers below. The
`imports` lane enforces the rules in `scripts/import-rules.tsv`, including no
cycles between modules or between packages of one layer. `devtools` and
`stockpicker` never import each other.

## Binding decisions

- **Time is abstract.** No schema, identifier or interface is keyed by
  calendar date; cadence is a duration in config.
- **Point in time.** Every stored bar carries its event time and fetch time;
  a query as of T returns neither kind of time after T.
- **Deterministic fills.** Orders fill at the tick's one price snapshot, in
  the same tick. There are no pending orders.
- **The ledger is the record.** State at any tick is replayed from events.
- **Research is pushed.** The harness fixes each tick's research set; a
  picker cannot request research.
- **Data stays out of the repo.** It lives in the data directory only.
