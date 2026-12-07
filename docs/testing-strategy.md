# Testing strategy

> **Owns:** which test layer a claim belongs in, and the rules every test follows. **Not here:** the lanes that run them (`quality-gates.md`).

## Layers

| Layer | Proves | How |
| --- | --- | --- |
| Unit | One function or module's behaviour | Plain inputs and `tmp_path`; no subprocess unless the code runs one |
| Integration | Parts working together through a real boundary: `./dev`, git, the tick runner | Scratch repos with a local bare remote, fake binaries, fixture data |
| Acceptance | One behaviour end to end through `sp` | `tests/acceptance/`, via `tests/stockpicker/cli/run_harness.py` |
| Live | The real Claude CLI and real Yahoo | `tests/live/live_<name>.py`, run only by its extra lane |

Unit, integration and acceptance tests run in the `unit` and `coverage` lanes. Put a
claim in the cheapest layer that can prove it.

## Rules

- **No network.** The suite runs with sockets blocked (pytest-socket, set in
  `pyproject.toml`); a test opening a socket fails. Subprocesses too: pass
  offline flags, such as `UV_OFFLINE`.
- **Every gate check has a failing case.** A fixture breaking the rule fails
  the check; a clean one passes.
- **Fakes.** Fixture bars and the fake source are in
  `tests/stockpicker/data/fakes.py`; a simulated experiment, its packages
  collected on a fake clock, in `tests/stockpicker/runner/simulated.py`; the fake `claude` in
  `tests/stockpicker/pickers/fake_claude.py`, on `PATH` in every non-live test.
- **Golden ledger.** The simulated experiment's ledger must match
  `tests/stockpicker/runner/golden/ledger.jsonl`; regenerate it only on
  purpose, with `uv run python -m tests.stockpicker.runner.golden`.
- **Data stays temporary.** An autouse fixture in `tests/conftest.py` points
  `$STOCKPICKER_DATA` at a temporary directory; build no other.
- **Fixtures are built in the test,** under `tmp_path`; one that would trip
  a repo check, such as a tracker reference, is assembled from pieces.
- **Determinism.** No sleeps for ordering, wall-clock assertions or
  test-order dependence; time comes from a fake clock.
- **Git in tests** uses the identity in `tests/conftest.py`, no user config.
- **Tests mirror the code, without `src/`:** `src/stockpicker/<a>/<b>.py` is
  tested in `tests/stockpicker/<a>/test_<b>.py`, and `devtools/<a>/<b>.py` in
  `tests/devtools/<a>/test_<b>.py`; a package's `__main__` is tested beside
  the module it runs.
