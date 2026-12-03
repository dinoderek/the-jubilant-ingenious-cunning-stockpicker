# Project structure

> **Owns:** where everything lives and where new code goes. **Not here:** why the layers are what they are (`architecture.md`), how the gates work (`quality-gates.md`).

## Layout

| Path | Holds |
| --- | --- |
| `dev` | The one developer script; it starts `devtools` on the pinned Python |
| `devtools/` | The `./dev` verbs, the lane runner, baselines and the gate checks (`devtools/checks/`) |
| `src/stockpicker/` | The harness, one package per layer |
| `experiments/` | One directory per experiment: `experiment.toml` and its prompt |
| `tests/` | Tests, mirroring the code: `tests/devtools/`, `tests/stockpicker/` |
| `typings/` | Type stubs for untyped dependencies, on mypy's path |
| `scripts/` | Registries: lanes, import rules, doc budgets, and `scripts/baselines/` |
| `docs/` | Persistent docs, indexed in `AGENTS.md` |
| `.github/` | CI and the PR template |

## Where new code goes

- **Harness code** goes in the package of its layer. A new package needs a
  `layer` row in `scripts/import-rules.tsv`, or the `imports` lane fails.
- **Core code** is one module per concern.
- **An untyped library** is imported by one module, typed by stubs in
  `typings/`: `src/stockpicker/core/calendar.py` for `exchange_calendars`,
  `src/stockpicker/data/yahoo.py` for `yfinance`. A newly used call needs a stub line.
- **An experiment** is a new directory under `experiments/`; no code changes.
- **A picker kind** or **report metric** is a module in `src/stockpicker/pickers/`
  or `src/stockpicker/report/` that registers with `register` in its package's `registry.py`.
- **An `sp` command** is a module in `src/stockpicker/cli/` that builds a
  `Command` from `src/stockpicker/cli/command.py`; `src/stockpicker/cli/app.py`
  lists it in `COMMANDS`.
- **A lane** is a row in `scripts/lanes.tsv`. A new check is a module in
  `devtools/checks/` registered in `CHECKS` in `devtools/checks/__init__.py`.
- **A dev tool** goes in the `dev` dependency group of `pyproject.toml`, pinned with `==`, then `uv lock`.
- **A doc** gets a budget row in `scripts/doc-budgets.tsv` if it needs more
  than the default, and a row in `AGENTS.md`.

`devtools/` uses only the standard library, so `./dev` with no verb runs
before any environment exists.
