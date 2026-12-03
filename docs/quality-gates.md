# Quality gates

> **Owns:** the gate lanes' intent, the quality targets, baselines, the doc rules, and debugging a failed gate. **Not here:** the lane list, thresholds and commands (`scripts/lanes.tsv`), where versions are pinned (`pyproject.toml`, `uv.lock`).

## Run the gates

`./dev test` runs every `required` lane in `scripts/lanes.tsv` in parallel,
with no fail-fast, and writes `.test-ai-results/summary.md` plus one log per
lane. `./dev test <lane>...` runs named lanes, `./dev test for <path>...` the
required lanes those paths trigger. `extra` lanes run only by name, never in
CI or the default run.

CI runs `./dev test` on every pull request and every push to `main`, and
uploads `.test-ai-results/` as the `test-ai-results` artifact. No required
lane is local-only.

## What each lane enforces

| Lane | Enforces | Configured in |
| --- | --- | --- |
| `format` | ruff's formatter | `pyproject.toml` |
| `lint` | ruff's linter, and inline suppressions against the baseline | `pyproject.toml`, `scripts/baselines/lint.tsv` |
| `types` | strict mypy | `pyproject.toml`, `scripts/baselines/types.tsv` |
| `unit` | the whole suite passes with no network | `pyproject.toml` |
| `coverage` | the suite's line and branch coverage, each against its own minimum | `scripts/lanes.tsv` |
| `complexity` | per function: cognitive complexity, lines, control nesting, parameters | `scripts/lanes.tsv`, `scripts/baselines/complexity.tsv` |
| `file-length` | lines per code or config file; Markdown and `uv.lock` are excepted | `scripts/lanes.tsv`, `scripts/baselines/file-length.tsv` |
| `imports` | the layer rules and no import cycles | `scripts/import-rules.tsv`, `scripts/baselines/imports.tsv` |
| `versions` | the pins agree, and the gates run on the pinned Python | `pyproject.toml`, `uv.lock` |
| `docs-check` | the doc rules below | `scripts/doc-budgets.tsv` |

The targets: coverage of at least 80% of lines and of branches; per function,
cognitive complexity at most 25, at most 200 lines, nesting at most 4, at most
5 parameters; at most 500 lines per file. The thresholds live only in the lane
commands.

`complexity` measures what `devtools/checks/complexity.py` defines: SonarSource
cognitive complexity; nesting counts `if`, loops, `try` and `match`, not
`with`; parameters exclude a method's `self` or `cls`. Each nested function
is measured on its own.

`imports` reads every import in `src/stockpicker/` and `devtools/`, including
those under `TYPE_CHECKING` and inside functions; tests are not checked.

`versions` requires `requires-python` to pin one minor version, every direct
dependency to be pinned with `==` to the version `uv.lock` holds, and no
other Python version source (`.python-version`, a workflow `python-version`).

## Baselines only shrink

Each row of a baseline in `scripts/baselines/` tolerates up to its count of
one rule's findings in one file. Above the count the lane fails; below it the
lane also fails until the row is lowered or deleted. Every baseline is empty.
An inline suppression is a `lint` finding of rule `suppression`, so it needs a
row.

Adding a row, raising a count, lowering a threshold, switching off a linter
rule or loosening a doc row is a hard stop: it needs the operator's agreement,
stated in the PR.

## Doc rules

`docs-check` treats every Markdown file in the repo as a persistent doc,
except under the `exempt` and `ephemeral` prefixes in
`scripts/doc-budgets.tsv`. `.github/` is exempt and the design directory
ephemeral. It enforces:

1. **Word budgets:** each doc's own or the default, and each `set` row's
   total. The `always-load` set must hold exactly `AGENTS.md` and the docs
   under its "Always load" heading.
2. **Links resolve and cited paths exist:** every relative link, and every
   code span with a `/` or naming a Markdown file, outside fenced blocks.
   Gitignored outputs count; spans with placeholders or spaces are skipped.
3. **The header:** one `> **Owns:** … **Not here:** …` line, first under the
   title.
4. **The index is complete:** every doc except `AGENTS.md` and `README.md`
   appears under its "Always load" or "Load on demand"; `CLAUDE.md` is a
   symlink to `AGENTS.md`.
5. **Lane citations are real:** every `./dev test <lane>` names a lane.
6. **No tracker or ephemeral references** in any file outside an ephemeral
   directory: no issue or PR number or URL, no path to a file in an ephemeral
   directory, and in Markdown and `.github/`, no plan or task ID.

## Fixing a failure

- Read the lane's log in `.test-ai-results/`, then rerun it alone with
  `./dev test <lane>`, or its check with `./dev check <name>`.
- `format`: run `uv run ruff format`. `lint`: `uv run ruff check --fix` fixes
  some findings.
- A baseline failure that says "lower or delete the row" means you fixed a
  violation: shrink the row.
- `versions` after changing a pin: run `uv lock`.
- In CI, download the run's `test-ai-results` artifact.
- A lane red on `main` itself is a hard stop, not something to work around.
