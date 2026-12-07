# AGENTS.md

> **Owns:** the rules every session in this repo follows, and the index of every doc. **Not here:** how each gate works (`docs/quality-gates.md`), where code goes (`docs/project-structure.md`).

`CLAUDE.md` links here. **Links are for depth, never rules.**

## Non-negotiables

1. **Every gate is mandatory.** Get `./dev test` green before every PR; CI
   runs the same command. A lane that cannot run here is a setup gap: fix it
   with `./dev doctor`, never skip it. Never report an unrun lane as passed,
   or fake evidence.
2. **Tests always.** Every code change adds or updates tests for the
   behaviour it changes, in the layer `docs/testing-strategy.md` assigns. A
   gate check gets a test proving it fails on a violation.
3. **Quality targets are gates, not advice.** The lanes in `scripts/lanes.tsv`
   enforce them; their thresholds live in that file, and
   `docs/quality-gates.md` says what each means. Existing violations live in
   the shrink-only baselines under `scripts/baselines/`; an inline
   suppression (`noqa`, `type: ignore`, `pragma: no cover`, `fmt: off`) needs a
   row.
4. **Hard stops.** Stop and ask the operator for:
   - engine's standard classes: a product decision the docs do not answer; a
     destructive or irreversible data change; auth, permissions or secrets;
     a public contract the design does not cover; a red gate on the default
     branch; deploying, paid services or sending messages; a card the default
     branch has invalidated; changed requirements; a review disagreement
     after a round; a missing tool, sign-in or setting; a denied permission
     in an unattended session;
   - **loosening a gate:** any change that lets more through a check. That
     includes a lower threshold; a baseline row or a higher count; an inline
     suppression; a linter rule or strict flag switched off, or a tool
     override; excluding a path from a lane or tool (coverage `omit` or
     `exclude_also`, ruff `extend-exclude`, a lane's `--exclude` or
     `--package`); demoting a lane to `extra` or removing it; dropping the
     socket block from pytest's options; moving a package down a layer or
     deleting a `forbid` row in `scripts/import-rules.tsv`; and a bigger word
     budget, or an `exempt`, `ephemeral` or `set` row added or widened in
     `scripts/doc-budgets.tsv`;
   - **a new runtime dependency.** The runtime dependencies are the ones
     `pyproject.toml` lists; dev tooling may be added.
5. **One version source.** `pyproject.toml` and `uv.lock` pin Python and
   every package. Run every verb and lane through `./dev`, which uses them.
   Docs cite those files, never a version.
6. **The repo is public.** Market data, research, transcripts and the ledger
   live only in the data directory, never in the repo.
7. **Docs describe the current state.** No history, no "previously", no
   changelog. Docs and code never cite an issue, a PR, a task or a plan, nor
   any file in the design directory, which is ephemeral. Commit messages and
   PR bodies may.

## Always load

Read these at each session start:

- `docs/project-brief.md`: what stockpicker is, its state, scope and stack.
- `docs/architecture.md`: components, layers and binding decisions.
- `docs/project-structure.md`: where everything lives and where new code goes.
- `docs/testing-strategy.md`: which test layer a claim belongs in.
- `docs/quality-gates.md`: lanes, targets, baselines, doc rules, failures.

## Load on demand

| If your task… | Load |
| --- | --- |
| changes the PR template or CI | `.github/pull_request_template.md`, `.github/workflows/ci.yml` |
| changes or runs an `sp` command | `docs/runbook.md` |
| changes universes, collection, packages, research or the cutoff guard | `docs/pipeline.md` |
| changes the research products, their citations or the company file's bar | `docs/research.md` |
| changes what a picker is served from a package, or how orders fill at the open | `docs/picker-inputs.md` |
| changes experiments' picker configurations, runs, the tick runner or replay | `docs/runs.md` |
| changes research review, rejected outputs or research sets | `docs/review.md` |
| changes the results tables, research tables or how `sp report` groups and spreads them | `docs/results.md` |
| decides something not yet settled | the drafts in the design directory; never cite them |

## Docs

- **The bar.** A persistent doc holds only what (1) the code an agent loads
  anyway does not make obvious; (2) spans code locations an agent is unlikely
  to load, typically to keep behaviour consistent; or (3) is a practice to
  follow. Cut the rest.
- **Header.** Every doc opens with one line, `> **Owns:** … **Not here:** …`.
- **Every link is a load trigger** ("if you are changing X, load Y"), never an
  unconditional "see also".
- **One place per fact.** Cite the registry that is the source
  (`scripts/lanes.tsv`, `scripts/import-rules.tsv`, `scripts/doc-budgets.tsv`,
  `pyproject.toml`); never restate it.
- **Budgets.** Set in `scripts/doc-budgets.tsv`; this file and the
  always-load docs share its `always-load` set. Over budget: split behind a
  load trigger, or cut what fails the bar.
- **Keep the docs true.** A change to layout, layers, tests, gates or versions
  updates its owning doc in the same PR. A new persistent doc gets a row
  above.

`./dev test docs-check` enforces these, except the bar, link wording, one
place per fact and keeping docs true: those are yours and the reviewer's.

## Workflow: worktree to merge

Build a task with engine's `build` skill. This repo sets the default mode:
**hands-off**. A build that names no mode merges on green without asking. Its
repo specifics:

- **Worktree:** `./dev worktree create <type>/<topic>` from the main checkout;
  `./dev worktree release <branch>` at cleanup.
- **Gate:** `./dev test`, plus CI.
- **Reviewer checklist:** this file.
- **PR body:** `.github/pull_request_template.md`.
- **Merge:** squash, on green local gates and CI, pinned to the reviewed head.
- **CI failure:** read the run's `test-ai-results` artifact.
- **Attribution:** commits and reviews name the actual harness and model.
