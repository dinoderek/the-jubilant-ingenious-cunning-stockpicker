"""`sp report` on scripted and simulated multi-run ledgers in the temporary data directory."""

import io
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.store import Ledger
from stockpicker.report.results import result_rows, results_index
from tests.stockpicker.report import scripted_results
from tests.stockpicker.report.scripted import record_script
from tests.stockpicker.runner.simulated import PICKER, Simulation, write_experiment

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
  2026-12-02T21:15:00Z  mvp.picker.1         2    200      40            0       2,000
  2026-12-03T21:15:00Z  mvp.picker.1         1     10       5            0           0
  total                 mvp.picker.1         4    310      65          300       3,000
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


@pytest.fixture
def results(data_dir: Path) -> None:
    data = DataDir(data_dir)
    scripted_results.record_script(Ledger(data), data)


@pytest.mark.usefixtures("scripted")
def test_report_shows_each_run_against_its_baselines_and_tokens_per_tick() -> None:
    status, text = sp()
    assert status == 0
    assert text.startswith(
        "no results\n\nexperiment (no experiment): 1 run, 0 baselines\n  runs: loose\n"
    )
    assert f"\n\n{MVP}\n{OTHER}" in text
    assert text.endswith(OTHER)


@pytest.mark.usefixtures("scripted")
def test_report_shows_only_the_experiments_named() -> None:
    assert sp("other", "mvp") == (0, f"no results match\n\n{MVP}\n{OTHER}")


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


def test_report_after_simulated_ticks_of_three_repeats_and_baselines(
    tmp_path: Path, data_dir: Path
) -> None:
    pickers = PICKER.replace("repeats = 1", "repeats = 3")
    experiment = write_experiment(tmp_path / "experiments", pickers=pickers)
    sim = Simulation(tmp_path, data_dir, experiment)
    *repeats, index, random = sim.runs
    sim.step()
    sim.step()
    status, text = sp()
    assert status == 0
    lines = text.splitlines()
    split = lines.index("")
    spread = [row.split() for row in lines[1 : split - 1]]
    assert [row[:4] for row in spread] == [
        ["experiment", "picker_id", "mode", "role"],
        ["sim", spread[1][1], "live", "picker"],
        ["sim", spread[2][1], "live", "baseline"],
        ["sim", spread[3][1], "live", "baseline"],
    ]
    assert [row[4] for row in spread[1:]] == ["3", "1", "1"]
    assert spread[1][1].startswith("lean-")
    assert spread[1][5] == spread[1][6] == spread[1][7] != spread[2][5]
    details = lines[split + 1 :]
    assert details[:3] == [
        "experiment sim: 3 runs, 2 baselines",
        f"  runs: {', '.join(f'{run} (claude)' for run in repeats)}",
        f"  baselines: {index} (buy-and-hold-index), {random} (random)",
    ]
    equity = details[details.index("equity (USD)") + 1 :]
    assert equity[0].split() == ["as", "of", *repeats, index, random]
    after = details[details.index("tokens") + 2 :]
    tokens = [row.split() for row in after[: after.index("")]]
    assert {row[1] for row in tokens} == set(repeats)
    assert [row.split()[0] for row in equity[1:4]] == [
        "2026-11-30T20:00:00Z",
        "2026-12-01T13:30:00Z",
        "2026-12-02T13:30:00Z",
    ]
    assert equity[1].split()[1:] == ["100000.00"] * 5
    assert equity[2].split()[1:] == ["100000.00"] * 5
    assert equity[4].split()[0] == "return"
    assert [row[:3] for row in tokens if row[0] != "total"][:3] == [
        ["2026-12-01T13:30:00Z", run, "1"] for run in repeats
    ]


def test_report_groups_and_selects_the_simulated_results(tmp_path: Path, data_dir: Path) -> None:
    pickers = PICKER.replace("repeats = 1", "repeats = 3")
    sim = Simulation(tmp_path, data_dir, write_experiment(tmp_path / "e", pickers=pickers))
    sim.step()
    sim.step()
    status, text = sp(
        "--by", "research_set_id,repeat", "--where", "picker_id=" + sim.config.pickers[0].id
    )
    assert status == 0
    rows = [line.split() for line in text.splitlines()[1:-2]]
    assert rows[0][:3] == ["research_set_id", "repeat", "mode"]
    assert len(rows) == 1 + 2 * 3
    assert {row[3] for row in rows[1:]} == {"picker"}
    assert text.splitlines()[-1] == f"  where picker_id={sim.config.pickers[0].id}"
    with results_index(sim.data) as connection:
        found = result_rows(connection)
        research = connection.execute("SELECT rejected, tokens > 0 FROM research_sets").fetchall()
        universes = connection.execute("SELECT name, symbols, instants FROM universes").fetchall()
        pickers_listed = connection.execute("SELECT count(*) FROM pickers").fetchone()
    assert len(found) == 5 * 2
    assert research == [(0, 1), (0, 1)]
    assert universes == [("sim", "AAPL KO MSFT", 2)]
    assert pickers_listed == (3,)


@pytest.mark.usefixtures("results")
def test_report_shows_the_spread_by_default_and_labels_replay_runs() -> None:
    status, text = sp()
    assert status == 0
    lines = text.splitlines()
    assert lines[:6] == [
        "returns",
        "  experiment  picker_id       mode    role      runs  lowest  median  highest  tokens",
        "  exp         lean-11111111   live    picker       3  -2.00%  +0.50%   +2.00%   7,805",
        "  exp         lean-11111111   replay  picker       1  +0.30%  +0.30%   +0.30%   3,345",
        "  exp         index-22222222  live    baseline     1  +0.40%  +0.40%   +0.40%       0",
        lines[5],
    ]
    assert (
        "  runs: lean-r1 (claude), lean-r2 (claude), lean-r3 (claude), replay-r1 (claude, replay)"
        in lines
    )
    assert "equity (USD)" in lines


@pytest.mark.usefixtures("results")
def test_report_with_by_or_where_shows_only_the_selected_table() -> None:
    status, text = sp(
        "--by", "instant", "--where", "mode=live", "--where", "picker_id=" + scripted_results.PICKER
    )
    assert status == 0
    assert text.splitlines()[0] == "returns"
    assert text.splitlines()[2].split()[:3] == ["2026-12-02T13:00:00Z", "live", "picker"]
    assert "equity" not in text
    assert "experiment exp" not in text
    status, text = sp("--where", "mode=replay")
    assert status == 0
    assert "equity" not in text
    assert [line.split()[:2] for line in text.splitlines()[2:3]] == [["exp", "lean-11111111"]]


@pytest.mark.usefixtures("results")
def test_named_experiments_limit_the_spread_and_the_details() -> None:
    assert sp("exp")[1].startswith("returns\n")
    status, text = sp("exp", "--by", "mode")
    assert status == 0
    assert text.splitlines()[1].split() == [
        "mode",
        "role",
        "runs",
        "lowest",
        "median",
        "highest",
        "tokens",
    ]


@pytest.mark.usefixtures("results")
@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--by", "nope"], "sp report: not a column to group or select by: 'nope'"),
        (["--where", "repeat"], "sp report: --where wants column=value, got 'repeat'"),
        (["--where", "repeat=1", "--where", "repeat=2"], "sp report: --where names repeat twice"),
        (["exp", "--where", "experiment=exp"], "sp report: name experiments or --where experiment"),
    ],
)
def test_report_refuses_a_query_it_cannot_answer(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sp(*argv) == (1, "")
    assert capsys.readouterr().err.startswith(message)


@pytest.mark.usefixtures("results")
def test_report_says_when_nothing_matches() -> None:
    assert sp("--where", "repeat=9") == (0, "no results match\n")


@pytest.mark.usefixtures("results")
def test_report_lists_the_research_behind_the_packages_an_experiment_was_served() -> None:
    status, text = sp("exp")
    assert status == 0
    table = text.split("research sessions\n")[1].splitlines()
    # Two outputs at each of the three instants, two sessions each, then the totals.
    assert len(table) == 1 + 3 * 2 * 2 + 4
    assert table[1].split() == [
        "2026-12-02T13:00:00Z",
        "market_feed",
        "market",
        "research",
        "1",
        "2",
        "1",
        "-",
    ]
    assert table[-4].split() == ["total", "market_feed", "research", "6", "3"]


@pytest.mark.usefixtures("results")
@pytest.mark.parametrize("argv", [["--by", "mode"], ["--where", "mode=live"]])
def test_report_reads_no_research_when_it_shows_no_detail_tables(
    argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("research was read")

    monkeypatch.setattr("stockpicker.cli.report.every_filed", refuse)
    assert sp(*argv)[0] == 0
    with pytest.raises(AssertionError, match="research was read"):
        sp()
