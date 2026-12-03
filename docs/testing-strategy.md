# Testing strategy

> **Owns:** which test layer a claim belongs in, and the rules every test follows. **Not here:** the lanes that run them (`quality-gates.md`).

## Layers

| Layer | Proves | How |
| --- | --- | --- |
| Unit | One function or module's behaviour | Plain inputs and `tmp_path` fixtures; no subprocess unless the code under test runs one |
| Integration | Parts working together through a real boundary: `./dev`, git, the tick runner | Scratch git repos with a local bare remote, fake binaries on `PATH`, fixture data |
| Live | The real Claude CLI and real Yahoo | `tests/live/live_<name>.py`, run only by name by its extra lane (`live-claude`, `live-yahoo`), never in CI |

Both unit and integration tests run in the `unit` and `coverage` lanes.
Put a claim in the cheapest layer that can prove it.

## Rules

- **No network.** The suite runs with sockets blocked (pytest-socket, set in
  `pyproject.toml`); a test that opens a network socket fails. Subprocesses
  a test starts must not reach the network either: pass offline flags, such
  as `UV_OFFLINE`.
- **Every gate check has a failing case.** A fixture that breaks the rule
  makes the check fail, and a clean one passes.
- **Fakes.** Fixture bars and the fake source are in
  `tests/stockpicker/data/fakes.py`; a simulated experiment on a fake clock in
  `tests/stockpicker/runner/simulated.py`; the fake `claude`, which
  `install` puts on `PATH`, in `tests/stockpicker/pickers/fake_claude.py`.
- **Data stays temporary.** An autouse fixture in `tests/conftest.py` points
  `$STOCKPICKER_DATA` at a temporary directory; never build a data directory
  anywhere else.
- **Fixtures are built in the test.** Write fixture files under `tmp_path`;
  a fixture that would trip a repo check itself, such as a tracker reference,
  is assembled from pieces.
- **Determinism.** No sleeps for ordering, no wall-clock assertions, no
  dependence on test order; time comes from a fake clock.
- **Git in tests** uses the identity in `tests/conftest.py` and no user
  config.
- **Tests mirror the code, without `src/`:** `src/stockpicker/<a>/<b>.py` is
  tested in `tests/stockpicker/<a>/test_<b>.py`, and `devtools/<a>/<b>.py` in
  `tests/devtools/<a>/test_<b>.py`; a package's `__main__` is tested beside
  the module it runs.
