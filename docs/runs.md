# Runs and ticks

> **Owns:** how experiments become runs, how the tick runner serves them packages and fills them, replay, the IDs each tick records, and what one `sp run` call does. **Not here:** packages, fill prices and the collector (`pipeline.md`), what a picker is served (`picker-inputs.md`), the `sp` commands (`runbook.md`).

## Picker configurations and runs

An experiment names one universe and lists picker configurations and
baselines (`src/stockpicker/core/config.py`). Under `[pickers.<name>]`,
set `backend = "codex"` or `backend = "claude"`. Omission means Claude
and has the same configuration ID as explicit Claude. Each model-backed
configuration's ID includes its backend, prompt, model, effort and portfolio
rules. A baseline's ID includes its kind, settings and portfolio rules.
Timeout, retries and repeats are left out. Different backends can consume
the same package in one experiment.

A run is one repeat of one configuration on one universe and research setting,
from one start (`src/stockpicker/runner/runs.py`); its ID is a content ID over
those. So:

- **An edit makes new runs,** and so does renaming a configuration, whose
  name is part of its ID. The old runs stop being ticked and keep their
  results; nothing migrates. Lowering `repeats` stops the repeats above it
  the same way; raising it adds runs.
- **Runs are shared.** Experiments listing the same configuration on the same
  universe from the same start share its runs; the report groups a run by the
  experiment in its `run` event. A shared run ticks with the timeout and
  retries of the first such experiment the runner is given.
- **Baselines are runs** like any other, with one repeat.

## The tick runner

`run_due` in `src/stockpicker/runner/tick.py` ticks every active run on its
universe's cadence. Its module docstring lists the steps each tick records.

- **It never collects.** It reads the package the collector saved for the
  tick's universe, instant and research settings, and the fill prices saved
  for that instant. A tick with no package does not run and records nothing.
- **Decide at the cutoff, fill at the open.** A run is valued at the
  package's last closes, the prices its picker sees, then decides. Its orders
  fill at the saved opens of the next session; until those are saved the
  tick waits, decided but unfilled, and holds back the run's later ticks. A
  later call fills it from the recorded decision, never deciding again.
- **Live or replay.** A live run consumes the newest package: a tick whose
  decision window passed is recorded as skipped. A replay run, created at a
  past start, walks every saved package from there in order, ignoring the
  window, and stops at the first tick without a package, or, once decided,
  without fill prices.
  Its `run` event and every tick's `package` event say `replay`.
- **Every tick names its inputs.** The `package` event records the package,
  universe, price set and research set IDs, the picker configuration's ID and
  the repeat, so a result traces back to exactly what was served. A run's
  `run` event also holds its configuration's settings and the portfolio rules;
  the results tables (`results.md`) list them.
- **One runner at a time** per data directory, under a lock.

## One call: `sp run`

`run_experiment` in `src/stockpicker/runner/orchestrate.py` composes the stages
for one experiment under the runner's lock. It adds no reuse of its own: each
stage looks its output up first, so a repeat writes nothing and starts no
session, and an interrupted call resumes.

- **Live.** It keeps the experiment's live runs and creates those missing,
  from now: a run's ID includes its start, so a repeat must find them. It
  captures the members' and held symbols' bars when the latest closed
  session is not stored or answered for, which must happen before a cutoff
  for the price set to count them; once the close is stored or answered for it captures nothing. A symbol answered
  without that close, whether halted or late, is not fetched again for it. It ticks the live runs, collects the package each
  tick lacks and the fill prices once the open has settled, and ticks again
  until nothing more is saved.
- **It never waits.** A tick decided before the open is reported not yet
  filled; the next call after the open fills it.
- **Replay.** With `--from` and `--to` it first refuses, writing nothing, a
  range that has not come, holds no tick, starts before the membership's
  valid-from date, or has an unsaved package beyond the collection window. It
  then creates replay runs from `--from`, collects each instant oldest first,
  and ticks only those runs, as of `--to`.
- **A failure stops collecting, not ticking.** A collection that fails, such
  as a source that is down, is reported and the call exits 1; what was saved
  stays, and ticks before the failed instant still run.
- **Research runs inside the call,** before the tick: a collection that
  outlasts the decision window costs a live tick its decision.
