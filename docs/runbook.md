# Operator runbook

> **Owns:** operating the harness: running experiments, capturing data, and reading state, ticks, universes, packages and the report. The results tables are `results.md`'s. **Not here:** how the parts fit (`architecture.md`), changing the code (`AGENTS.md`).

## Before you start

Run every command from the repo root, through `uv run sp`. `sp run` reads the
experiments under `experiments/`, and `sp run` and `sp capture` the universes
under `universes/`; `--experiments <dir>` and `--universes <dir>` change where.
The other commands read the data directory only. Set `$STOCKPICKER_DATA` to the
data directory's absolute path, or accept `~/stockpicker-data`. Use the same
value everywhere, cron included: a command pointed at another directory sees
another ledger.

## Run an experiment

```sh
uv run sp run mvp                                   # everything due, live
uv run sp run mvp --from 2026-12-01T00:00:00Z --to 2026-12-05T00:00:00Z
```

`sp run` collects prices and research, creates the runs, ticks them and
records their fills, reusing whatever is saved: a repeat writes nothing and
starts no session, printing "nothing to do" once nothing is pending, and an
interrupted call resumes (`docs/runs.md`). It never waits: a tick
decided before the open prints "decided, not yet filled", and a call after
the open fills it. With `--from` and `--to` it replays that past range as
replay runs, inside the universe's collection window; a range outside it
fails before any work. Only one `sp run` works on a data directory at a time.

Its output names the runs and how many are new, the capture it ran, the
packages saved and reused, and one line per tick instant counting its runs by
state: filled (with fills and rejected orders), decided but not yet filled,
skipped past the decision window, or waiting for a package. A held run is
counted too: `sp tick show` says why. Exit status 1 means something could not
be done, and stderr says what; 2 means the experiment or universe cannot be
read, or the flags are wrong.

Schedule it so one call falls before each cutoff, to capture, and one after
each open, to fill; every call between is cheap. For the starter universe
(cutoff 08:30 New York):

```text
CRON_TZ=America/New_York
*/15 8-10 * * 1-5  cd /path/to/repo && uv run sp run mvp
```

Give the decision window room for the research that runs before the tick. A
call that finds another running exits 1 with a message; that is expected while
a long collection runs.

## Capture market data

```sh
uv run sp capture                       # every universe's current members, resuming
uv run sp capture --universe starter    # one universe
uv run sp capture --start 2025-01-01T00:00:00Z   # backfill from an instant
```

Capture by hand to backfill history or to grow the archive between
collections. Exit status 1 means some symbols were still missing after the
retries; everything else was stored, and the summary names them. Run it
again later. Exit status 2 means a universe could not be read, or its
membership is not valid yet.

## Read a run's state

```sh
uv run sp state mvp-r1-1a2b3c4d                            # after its last tick
uv run sp state mvp-r1-1a2b3c4d --at 2026-12-03T21:15:00Z  # at an instant
```

It prints cash, each position at its latest price, and the total value,
rebuilt from the ledger. A position no tick has priced yet shows "no price
yet" and makes the value unknown.

## Read one tick

```sh
uv run sp tick show mvp-r1-1a2b3c4d 3      # tick 3
uv run sp tick show mvp-r1-1a2b3c4d 0      # the run's start
```

It prints every event the run recorded at that tick, in order: the package
served with its universe, price set, research set, picker configuration and
repeat; the last closes and the valuation at them; the briefing; the orders
with their reasons and notes; the session summary with tokens and a pointer
to each transcript in the data directory; the fills at the open; and the
execution, which lists any rejected orders with the broker's reason. A held
tick says why in the orders' `error`. A decided tick with no execution yet is
waiting for its opening prices.

## Read the report

```sh
uv run sp report                                  # every experiment
uv run sp report mvp                              # only these experiments
uv run sp report --by instant --where mode=live   # the spread at each instant
uv run sp report --by picker_id,repeat --where universe_id=starter-3f2a91c0
```

The report reads the data directory only; it never fetches prices or runs a
model, so it is safe to run any time, even while the tick runner runs. It
starts with the `returns` table, from the results tables (`docs/results.md`):
one row per group of runs with the lowest, median and highest return across
the group's runs, and their tokens. Grouped by experiment and picker
configuration, a configuration's repeats are one row, with the baselines in
rows of their own beside it. A `replay` mode row is a replay run, never merged
with live runs.

`--by` takes comma-separated columns, `--where column=value` keeps rows (`a,b`
for either; repeat it for more columns); the columns are experiment, run,
repeat, mode, instant, universe_id, price_set_id, research_set_id, picker_id,
model_id and status. Naming experiments is `--where experiment=…`. With `--by`
or `--where` the report is that table alone; without them each experiment then
lists its picker runs and baselines (replay runs say so), then one table per
report metric:

- **equity:** one row per instant any run started or was valued, one column
  per run, picker runs first. A blank cell means the run was not valued then,
  such as a skipped tick; `unpriced` means a holding had no price yet. The
  last row is each run's return: its last priced value against its starting
  cash. Compare a picker's column with the baselines'.
- **tokens:** one row per tick for each picker run that ran model sessions,
  then a total per run. `sessions` counts every session, retries and repairs
  included. `input` is fresh input; `cache write` and `cache read` are input
  written to and read from the prompt cache. Research belongs to the
  universe's packages, not to a run: its tokens are in the research sets'
  table, not in the report.

An experiment that recorded no picker session has no tokens table.

## Inspect a universe or package

```sh
uv run sp universe show starter-3f2a91c0   # a resolved universe, by ID
uv run sp package show starter-1a2b3c4d    # a package, by ID
```

`sp universe show` prints the members and every instant resolved with them.
`sp package show` prints the package's universe, its price set's held and
missing symbols, its research set's withheld symbols and gaps with their
reasons, and its fill prices, or "not saved yet". Neither changes a record;
an unknown ID exits 1.

## When something looks wrong

- Never edit or delete files in the data directory: the ledger is append-only
  and a hand edit can stop every command from reading it. The SQLite index is
  rebuilt from the files whenever they differ.
- A run that should exist but is missing from `sp report`: check that
  `$STOCKPICKER_DATA` is the same as when it was created.
- A picker that held: `sp tick show` on that tick names the error, and the
  session's transcript holds the full CLI output.
- When the cutoff guard refuses a session, the picker run holds, with the
  reason recorded. "Not in the cutoff table" means the CLI reports a new
  model ID: add its row, with its published cutoff and source, to
  `src/stockpicker/pickers/models.toml` (`docs/pipeline.md`, "Cutoff guard").
