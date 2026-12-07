# Operator runbook

> **Owns:** operating the harness: capturing data, creating runs, scheduling ticks, and reading state, ticks, universes, packages and the report. **Not here:** how the parts fit (`architecture.md`), changing the code (`AGENTS.md`).

## Before you start

Run every command from the repo root, through `uv run sp`. `sp capture`,
`sp run create` and `sp tick` read the experiments under `experiments/`
unless `--experiments <dir>` says otherwise; the others read the ledger only.
Set `$STOCKPICKER_DATA` to the data directory's absolute path, or accept
`~/stockpicker-data`. Use the same value everywhere, cron included: a command
pointed at another directory sees another ledger.

`sp tick` needs the `claude` CLI on `PATH`, signed in: the Claude picker runs
sessions, and every run's tick, a baseline's included, refreshes stale
research through researcher sessions.

## Capture market data

```sh
uv run sp capture                       # every experiment's universe, resuming
uv run sp capture --experiment mvp      # one experiment
uv run sp capture --start 2025-01-01T00:00:00Z   # backfill from an instant
```

Each tick captures what it needs, so capture by hand only to backfill history
or to grow the archive between ticks. Exit status 1 means some symbols were
still missing after the retries; everything else was stored, and the summary
names them. Run it again later.

## Create runs

```sh
uv run sp run create          # every experiment
uv run sp run create mvp      # one experiment
```

This creates each run the experiment's config asks for and the ledger lacks:
`<experiment>.picker.<n>` for the picker runs and `<experiment>.<baseline>` for
each baseline. New runs start now; their first tick is the first the clock
gives at or after that. A repeat creates nothing. Raising `runs` in the config and
running it again adds the new runs; existing ones are never changed.

A run follows its experiment's current config: edit the prompt or settings and
the next tick uses them, recording the config's fingerprint with the decision.

## Schedule ticks

`sp tick` runs every tick that is due, for every active run, and is safe to
repeat: a tick already done is not run again, and an interrupted one resumes
without trading twice. So schedule it often, more often than the cadence,
and let it decide what is due. With the session cadence (`after_close` in the
config) every 15 minutes is plenty:

```sh
# crontab -e
*/15 * * * * cd ~/src/stockpicker && STOCKPICKER_DATA=~/stockpicker-data ~/.local/bin/uv run sp tick >> ~/stockpicker-tick.log 2>&1
```

Cron's `PATH` is short: name `uv` by its full path, and make sure the `claude`
CLI is on the `PATH` cron gives, or set `PATH` in the crontab.

What to expect:

- One line per tick run or skipped, then one per run that could not tick.
  Exit status 1 means some run could not tick; the line says why (often a
  config edit that made its kind or settings invalid). Fix it and the next
  call carries on.
- A tick whose decision window (`decision_window`) passed before `sp tick`
  ran is recorded as skipped and never backfilled. If the machine sleeps
  through the window, that tick is lost; keep the schedule well inside it.
- Only one `sp tick` runs at a time per data directory; a second one stops
  with "another sp tick is running" and exit status 1. Harmless under cron.
- When the Claude usage limit is reached, the picker run holds its positions
  for that tick and research keeps its older dossiers. Nothing to do; the
  next tick tries again.
- When the cutoff guard refuses a session, the picker run holds and research
  keeps its older dossiers, with the reason recorded. "Not in the cutoff
  table" means the CLI reports a new model ID: add its row, with its
  published cutoff and source, to `src/stockpicker/pickers/models.toml`
  (`docs/pipeline.md`, "Cutoff guard").

## Read a run's state

```sh
uv run sp state mvp.picker.1                            # after its last tick
uv run sp state mvp.picker.1 --at 2026-12-03T21:15:00Z  # at an instant
```

It prints cash, each position at its latest price, and the total value,
rebuilt from the ledger. A position no snapshot has priced yet shows "no price
yet" and makes the value unknown.

## Read one tick

```sh
uv run sp tick show mvp.picker.1 3      # tick 3
uv run sp tick show mvp.picker.1 0      # the run's start
```

It prints every event the run recorded at that tick, in order: the capture and
price snapshot, the valuation, the research set served, the briefing, the
orders with their reasons and notes, the session summary with tokens and a
pointer to each transcript in the data directory, the fills,
and the execution, which lists any rejected orders with the broker's reason.
A held tick says why in the orders' `error`.

## Read the report

```sh
uv run sp report              # every experiment in the ledger
uv run sp report mvp          # only these experiments
```

The report reads the ledger only; it never fetches prices or runs a model, so
it is safe to run any time, even while `sp tick` runs. For each experiment it
lists its picker runs and baselines, then one table per report metric:

- **equity:** one row per instant any run started or was valued, one column
  per run, picker runs first. A blank cell means the run was not valued then,
  such as a skipped tick; `unpriced` means a holding had no price yet. The
  last row is each run's return: its last priced value against its starting
  cash. Compare a picker's column with the baselines'.
- **tokens:** one row per tick for each picker run that ran model sessions,
  and one for `research` when dossiers were refreshed, then a total per row
  owner. `sessions` counts every session, retries and repairs included.
  `input` is fresh input; `cache write` and `cache read` are input written to
  and read from the prompt cache. Research is shared by every run of an
  experiment, so it is counted once, not per run.

An experiment that recorded neither a picker session nor a dossier refresh
has no tokens table.

## Inspect a universe or package

```sh
uv run sp universe show starter-3f2a91c0   # a resolved universe, by ID
uv run sp package show starter-1a2b3c4d    # a package, by ID
```

`sp universe show` prints the members and every instant resolved with them.
`sp package show` prints the package's universe, its price set's held and
missing symbols, its research set's withheld symbols and gaps with their
reasons, and its fill prices, or "not saved yet". Both only read the data
directory; an unknown ID exits 1.

## When something looks wrong

- Never edit or delete files in the data directory: the ledger is append-only
  and a hand edit can stop every command from reading it. The SQLite index is
  rebuilt from the files whenever they differ.
- A run that should exist but is missing from `sp report`: check that
  `$STOCKPICKER_DATA` is the same as when it was created.
- A picker that held: `sp tick show` on that tick names the error, and the
  session's transcript holds the full CLI output.
