"""`sp report` on scripted and simulated multi-run ledgers in the temporary data directory."""

import io
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.store import Ledger
from tests.stockpicker.cli.simulated_sp import SimulatedSp
from tests.stockpicker.report.scripted import record_script
from tests.stockpicker.runner.simulated import CLOSES, write_experiment

MVP = """\
experiment mvp: 1 run, 2 baselines
  runs: mvp.picker.1 (claude)
  baselines: mvp.equal-weight (equal-weight), mvp.index (buy-and-hold-index)

equity (USD)
  as of                 mvp.picker.1  mvp.equal-weight  mvp.index
  2026-12-01T21:00:00Z     100000.00         100000.00  100000.00
  2026-12-01T21:15:00Z     100000.00         100000.00  100000.00
  2026-12-02T21:15:00Z     101000.50                     99500.00
  2026-12-03T21:15:00Z      unpriced         102345.68   99000.00
  return                      +1.00%            +2.35%     -1.00%

tokens
  as of                 by            sessions  input  output  cache write  cache read
  2026-12-01T21:15:00Z  mvp.picker.1         1    100      20          300       1,000
  2026-12-01T21:15:00Z  research             3    110   1,100           10           5
  2026-12-02T21:15:00Z  mvp.picker.1         2    200      40            0       2,000
  2026-12-03T21:15:00Z  mvp.picker.1         1     10       5            0           0
  total                 mvp.picker.1         4    310      65          300       3,000
  total                 research             3    110   1,100           10           5
  research is shared by every run of the experiment and counted once
"""

OTHER = """\
experiment other: 1 run, 0 baselines
  runs: other.picker.1 (claude)

equity (USD)
  as of                 other.picker.1
  2026-12-01T21:00:00Z       100000.00
  2026-12-01T21:15:00Z       100001.00
  return                        +0.00%
"""


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(["report", *argv], out=out), out.getvalue()


@pytest.fixture
def scripted(data_dir: Path) -> None:
    record_script(Ledger(DataDir(data_dir)))


@pytest.mark.usefixtures("scripted")
def test_report_shows_each_run_against_its_baselines_and_tokens_per_tick() -> None:
    status, text = sp()
    assert status == 0
    assert text.startswith("experiment (no experiment): 1 run, 0 baselines\n  runs: loose\n")
    assert f"\n\n{MVP}\n{OTHER}" in text
    assert text.endswith(OTHER)


@pytest.mark.usefixtures("scripted")
def test_report_shows_only_the_experiments_named() -> None:
    assert sp("other", "mvp") == (0, f"{MVP}\n{OTHER}")


@pytest.mark.usefixtures("scripted")
def test_report_refuses_an_unknown_experiment(capsys: pytest.CaptureFixture[str]) -> None:
    assert sp("mvp", "nope") == (1, "")
    assert capsys.readouterr().err == "sp report: no runs of experiment 'nope' in the ledger\n"


def test_report_on_an_empty_ledger(data_dir: Path) -> None:
    DataDir(data_dir).ensure()
    assert sp() == (0, "no runs in the ledger\n")


def test_report_needs_a_data_directory(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STOCKPICKER_DATA", str(data_dir / "missing"))
    assert sp() == (1, "")
    assert capsys.readouterr().err.startswith("sp report: no data directory at ")


def test_report_after_simulated_ticks_of_a_claude_run_and_baselines(tmp_path: Path) -> None:
    simulated = SimulatedSp(tmp_path, experiment=False)
    write_experiment(simulated.experiments, picker="claude")
    assert simulated("run", "create")[0] == 0
    for close in (CLOSES[3], CLOSES[4]):
        simulated.clock.current = close + timedelta(minutes=16)
        assert simulated("tick")[0] == 0
    status, text = sp()
    assert status == 0
    lines = text.splitlines()
    assert lines[:3] == [
        "experiment sim: 1 run, 2 baselines",
        "  runs: sim.picker.1 (claude)",
        "  baselines: sim.index (buy-and-hold-index), sim.random (random)",
    ]
    equity = lines[lines.index("equity (USD)") + 1 :]
    assert equity[0].split() == ["as", "of", "sim.picker.1", "sim.index", "sim.random"]
    assert equity[1].split()[1:] == ["100000.00"] * 3
    assert [row.split()[0] for row in equity[2:4]] == [
        "2026-11-30T21:15:00Z",
        "2026-12-01T21:15:00Z",
    ]
    assert equity[4].startswith("  return")
    tokens = [row.split() for row in lines[lines.index("tokens") + 2 :]]
    assert [row[:3] for row in tokens[:4]] == [
        ["2026-11-30T21:15:00Z", "sim.picker.1", "1"],
        ["2026-11-30T21:15:00Z", "research", "4"],
        ["2026-12-01T21:15:00Z", "sim.picker.1", "1"],
        ["total", "sim.picker.1", "2"],
    ]
    assert tokens[4][:3] == ["total", "research", "4"]
