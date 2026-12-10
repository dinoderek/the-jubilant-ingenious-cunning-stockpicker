# Project brief

> **Owns:** what stockpicker is, its state, scope and stack. **Not here:** how the parts fit (`architecture.md`), where code lives (`project-structure.md`).

## What

A harness that runs AI stock-picking experiments on virtual portfolios and
compares them with baselines. A collector saves, for each universe tick, a
package of prices and research; every run's picker reads that package in a
workspace, its orders fill at the next open, and everything is recorded in an
append-only ledger. A report compares each run's equity with the baselines, and
its token use.

Pickers use headless Claude or Codex CLI sessions with file tools only. The
baselines (buy-and-hold index, equal weight, seeded random) use the same
picker interface and broker.

## State

The repo has its guard rails (`./dev`, the gate lanes, CI and the docs
check). `sp run` does everything due for an experiment: it collects each
tick's package and opening prices, decides each run's tick on its
package and fills it at the open, live or replaying a past range. `sp capture`
stores daily Yahoo bars point in time. The ledger backs `sp state`,
`sp tick show` and `sp report`.

## Scope

In: universes with a cadence and an exchange calendar, market data from Yahoo
Finance, fills at the next open, research pushed to pickers in packages,
replay over saved packages, experiment configs, baselines, the report, and
live test lanes against the real integrations.

Out: a replay sandbox, other picker CLIs, other data sources, research
on request, intraday capture, limit and stop orders, shorting and leverage,
and sharing data between machines.

## Stack

- Python, managed with `uv`; `pyproject.toml` and `uv.lock` are the only
  version sources.
- Runtime dependencies: `yfinance` and `exchange_calendars`.
- Storage: JSON Lines and CSV files in the data directory, the source of
  truth, with a SQLite index rebuilt from them.
- Gates: ruff, strict mypy, pytest with coverage, and checks of our own in
  `devtools/`.
