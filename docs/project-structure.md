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
| `scripts/` | Registries: lanes, import rules, doc budgets, and `scripts/baselines/` |
| `docs/` | Persistent docs, indexed in `AGENTS.md` |
| `.github/` | CI and the PR template |

## Where new code goes

- **Harness code** goes in the package of its layer. A new package needs a
  `layer` row in `scripts/import-rules.tsv`, or the `imports` lane fails.
- **Core code** is one module per concern: `types`, `clock`, `config`,
  `datadir`, `records`, `index`. `calendar` is the only importer of
  `exchange_calendars`, which ships no types.
- **An experiment** is a new directory under `experiments/`; no code changes.
- **An `sp` command** is a module in `src/stockpicker/cli/` that builds a
  `Command` from `src/stockpicker/cli/command.py`; `src/stockpicker/cli/app.py`
  imports it and appends it to `COMMANDS`.
- **A lane** is a row in `scripts/lanes.tsv`. A new check is a module in
  `devtools/checks/` registered in `CHECKS` in `devtools/checks/__init__.py`,
  with tests mirrored under `tests/`.
- **A runtime dependency** is a hard stop; a dev tool goes in the `dev`
  dependency group of `pyproject.toml`, pinned with `==`, then `uv lock`.
- **A doc** gets a budget row in `scripts/doc-budgets.tsv` if it needs more
  than the default, and a row in `AGENTS.md`.

`devtools/` uses only the standard library, so `./dev` with no verb runs
before any environment exists.
