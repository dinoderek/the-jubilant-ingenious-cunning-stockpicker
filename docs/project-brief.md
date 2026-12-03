# Project brief

> **Owns:** what stockpicker is, its state, scope and stack. **Not here:** how the parts fit (`architecture.md`), where code lives (`project-structure.md`).

## What

A harness that runs AI stock-picking experiments on virtual portfolios and
compares them with baselines. Each tick it fixes a price snapshot and a
research set, gives every run's picker a workspace to read, fills the orders
the picker writes at that snapshot, and records everything in an append-only
ledger. A report compares each run's equity with the baselines, and its token
use.

The picker is a headless Claude CLI session with file tools only. The
baselines (buy-and-hold index, equal weight, seeded random) use the same
picker interface and broker.

## State

The repo has its guard rails (the `./dev` script, the gate lanes, CI and the
docs check). The core layer has the types, the clock with its exchange
calendar, experiment config loading and the data-directory helpers. The
broker fills target weights; the data layer captures daily bars from Yahoo into
a point-in-time store (`sp capture`); the ledger backs `sp state` and
`sp tick show`. Other layers are empty.

## Scope

In: a live clock driven by a configured cadence and an exchange calendar,
market data captured from Yahoo Finance, immediate fills at the tick's
snapshot, research pushed to pickers by the harness, experiment configs,
baselines, the report, and live test lanes against the real integrations.

Out: replay and its sandbox, other picker CLIs, other data sources, research
on request, intraday capture, limit and stop orders, shorting and leverage,
and sharing data between machines.

## Stack

- Python, managed with `uv`; `pyproject.toml` and `uv.lock` are the only
  version sources.
- Runtime dependencies: `yfinance` and `exchange_calendars` only.
- Storage: JSON Lines and CSV files in the data directory, the source of
  truth, with a SQLite index rebuilt from them.
- Gates: ruff, strict mypy, pytest with coverage, and checks of our own in
  `devtools/`.
