"""Each tick's research set, through the tick runner: a fake clock, fixture bars and the
fake `claude` scripting the researcher sessions."""

import io
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.cli import main
from stockpicker.cli.tick import tick_command
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.filed import read_transcript
from stockpicker.research.dossiers import MARKET, Researcher, read_dossier, store_dossier
from stockpicker.research.refresh import INDEX, OVERVIEW, served
from stockpicker.research.researcher import check
from tests.stockpicker.pickers.fake_claude_install import FakeClaude, Settings, install
from tests.stockpicker.pickers.test_claude import FAKE_TOKENS
from tests.stockpicker.runner.simulated import (
    BASELINES,
    INTERVAL,
    NO_BASELINES,
    SESSION,
    START,
    Simulation,
    write_experiment,
)
from tests.stockpicker.runner.test_tick import crash_before

RUN = "sim.picker.1"
SYMBOLS = ["AAPL", "MSFT", "KO"]
SUBJECTS = [MARKET, *SYMBOLS]
FILES = {MARKET: OVERVIEW, **{s: f"{s}.md" for s in SYMBOLS}}


@dataclass(frozen=True)
class Setup:
    """The simulated experiment's research settings, and its picker and baselines."""

    cadence: str = SESSION
    max_age: str = "7d"
    concurrency: int = 4
    picker: str = "equal-weight"
    baselines: str = NO_BASELINES


def simulate(tmp_path: Path, data_dir: Path, setup: Setup = Setup()) -> Simulation:
    directory = write_experiment(
        tmp_path, cadence=setup.cadence, picker=setup.picker, baselines=setup.baselines
    )
    config = directory / "experiment.toml"
    text = config.read_text(encoding="utf-8")
    text = text.replace('dossier_max_age = "7d"', f'dossier_max_age = "{setup.max_age}"')
    text = text.replace("concurrency = 4", f"concurrency = {setup.concurrency}")
    config.write_text(text, encoding="utf-8")
    return Simulation(data_dir, directory)


def research_set(sim: Simulation, tick: int, run: str = RUN) -> dict[str, Any]:
    return dict(next(e for e in sim.events(run, tick) if e.kind == "research-set").data)


def refreshed(sim: Simulation, tick: int) -> list[str]:
    return [r["subject"] for r in research_set(sim, tick)["refreshes"]]


def pointers(sim: Simulation, tick: int) -> dict[str, str | None]:
    return {d["subject"]: d["dossier"] for d in research_set(sim, tick)["dossiers"]}


def test_the_first_tick_builds_every_dossier_and_the_overview(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    sim.step()
    fixed = research_set(sim, 1)
    assert fixed["as_of"] == "2026-11-30T21:16:00Z"
    assert fixed["max_age"] == "1w"
    assert fixed["researcher"] == {"prompt_version": 1, "model": "sonnet", "effort": "medium"}
    assert [r["subject"] for r in fixed["refreshes"]] == SUBJECTS
    for refresh in fixed["refreshes"]:
        assert refresh["outcome"] == "dossier"
        assert (refresh["error"], refresh["attempts"], refresh["tokens"]) == (None, 1, FAKE_TOKENS)
        (session,) = refresh["sessions"]
        assert (session["outcome"], session["exit"], session["problems"]) == ("ok", 0, [])
        transcript = read_transcript(sim.data, session["transcript"])
        assert (transcript["experiment"], transcript["subject"]) == ("sim", refresh["subject"])
        assert transcript["purpose"] == "research"
    for entry, refresh in zip(fixed["dossiers"], fixed["refreshes"], strict=True):
        assert entry["dossier"] == refresh["dossier"]
        assert (entry["created"], entry["age"]) == ("2026-11-30T21:16:00Z", "0s")
        dossier = read_dossier(sim.data, entry["dossier"])
        assert dossier.subject == entry["subject"]
        assert check(dossier.text, dossier.subject) == ()
    assert fake.researched() == sorted((s, "dossier") for s in SUBJECTS)


def test_a_later_tick_within_the_maximum_age_regenerates_none(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir)
    sim.step()
    sim.step()
    assert refreshed(sim, 2) == []
    assert pointers(sim, 2) == pointers(sim, 1)
    ages = {d["subject"]: d["age"] for d in research_set(sim, 2)["dossiers"]}
    assert ages == dict.fromkeys(SUBJECTS, "1d")
    assert len(fake.research_calls()) == 4


def test_past_the_age_only_the_stale_dossiers_regenerate(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "ok", research="AAPL=crash,crash,dossier")
    sim = simulate(tmp_path, data_dir, Setup(max_age="36h"))
    for _ in range(3):
        sim.step()
    assert pointers(sim, 1)["AAPL"] is None
    assert refreshed(sim, 1) == SUBJECTS
    # AAPL has none, so it is stale; the others are a day old.
    assert refreshed(sim, 2) == ["AAPL"]
    # Two days on, the first tick's dossiers are past 36 hours; AAPL's is a day old.
    assert refreshed(sim, 3) == [MARKET, "MSFT", "KO"]
    assert pointers(sim, 3)["AAPL"] == pointers(sim, 2)["AAPL"]


def test_a_failed_refresh_keeps_the_old_dossier_and_records_the_failure(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "ok", research="AAPL=dossier,crash,bad")
    sim = simulate(tmp_path, data_dir, Setup(max_age="12h"))
    sim.step()
    result = sim.step()[0]
    assert result.error is None
    fixed = research_set(sim, 2)
    failed = next(r for r in fixed["refreshes"] if r["subject"] == "AAPL")
    assert failed["outcome"] == "failed"
    assert failed["dossier"] is None
    assert failed["attempts"] == 2
    assert [s["outcome"] for s in failed["sessions"]] == ["crash", "ok"]
    assert failed["sessions"][1]["problems"] == failed["error"].split("; ")
    assert failed["error"].startswith("dossier.md lacks the heading '## Business'")
    kept = next(d for d in fixed["dossiers"] if d["subject"] == "AAPL")
    assert kept["dossier"] == pointers(sim, 1)["AAPL"]
    assert (kept["created"], kept["age"]) == ("2026-11-30T21:16:00Z", "1d")
    assert pointers(sim, 2)["MSFT"] != pointers(sim, 1)["MSFT"]
    files = served(sim.data, fixed).files
    assert "| AAPL | `AAPL.md` | 2026-11-30T21:16:00Z | 1d |" in files[INDEX]
    assert files["AAPL.md"].startswith("> AAPL: created 2026-11-30T21:16:00Z, 1d before")


def test_researchers_never_run_more_at_once_than_the_cap(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(gather=2))
    sim = simulate(tmp_path, data_dir, Setup(concurrency=2))
    sim.step()
    calls = fake.research_calls()
    assert len(calls) == 4
    assert max(call["running"] for call in calls) == 2


def test_the_ledgers_set_is_what_the_workspace_served_and_tick_show_lists_it(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir, Setup(picker="claude"))
    sim.step()
    sim.step()
    for tick, call in enumerate(fake.calls(), start=1):
        fixed = research_set(sim, tick)
        assert call["research"] == served(sim.data, fixed).files
        assert sorted(call["research"]) == sorted([INDEX, *FILES.values()])
        for entry in fixed["dossiers"]:
            name = FILES[entry["subject"]]
            text = read_dossier(sim.data, entry["dossier"]).text
            assert call["research"][name].endswith(text)
            row = f"| {entry['subject']} | `{name}` | {entry['created']} |"
            assert row in call["research"][INDEX]
    out = io.StringIO()
    assert main(["tick", "show", RUN, "2"], (tick_command(),), out) == 0
    shown = out.getvalue()
    assert "[research-set] research-set" in shown
    for pointer in pointers(sim, 2).values():
        assert f"dossier: {pointer}" in shown


@pytest.mark.parametrize(
    ("cadence", "max_age"),
    [(SESSION, "36h"), (INTERVAL, "7m")],
    ids=["session", "five-minutes"],
)
def test_two_cadences_research_alike_with_ages_as_durations(
    tmp_path: Path, data_dir: Path, cadence: str, max_age: str
) -> None:
    sim = simulate(tmp_path, data_dir, Setup(cadence=cadence, max_age=max_age))
    for _ in range(5):
        sim.step()
    regenerated = [refreshed(sim, tick) for tick in range(1, 6)]
    assert regenerated == [SUBJECTS, [], SUBJECTS, [], SUBJECTS]


def test_runs_share_one_research_set_and_a_resumed_tick_serves_it_again(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake: FakeClaude = install(tmp_path, monkeypatch, "ok")
    sim = simulate(tmp_path, data_dir, Setup(max_age="12h", baselines=BASELINES))
    sim.step()
    assert len(fake.research_calls()) == 4
    assert {str(research_set(sim, 1, run)) for run in sim.runs} == {str(research_set(sim, 1))}
    crash_before(monkeypatch, "briefing")
    with pytest.raises(RuntimeError):
        sim.step()
    monkeypatch.undo()
    assert len(fake.research_calls()) == 8
    sim.clock.current += timedelta(minutes=10)
    sim.run()
    assert len(fake.research_calls()) == 8
    assert refreshed(sim, 2) == SUBJECTS
    assert {str(research_set(sim, 2, run)) for run in sim.runs} == {str(research_set(sim, 2))}


def test_the_usage_limit_halts_research_and_the_picker_still_decides(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", research="market=usage-limit")
    sim = simulate(tmp_path, data_dir, Setup(concurrency=1))
    (result,) = sim.step()
    assert (result.error, result.fills) == (None, 3)
    fixed = research_set(sim, 1)
    outcomes = [(r["subject"], r["outcome"], r["attempts"]) for r in fixed["refreshes"]]
    assert outcomes == [
        (MARKET, "usage-limit", 1),
        *((s, "not-started", 0) for s in SYMBOLS),
    ]
    assert fixed["refreshes"][0]["error"] == "the Claude usage limit is reached"
    assert fixed["refreshes"][1]["error"].startswith("the usage limit halted research")
    assert set(pointers(sim, 1).values()) == {None}
    assert fake.researched() == [(MARKET, "usage-limit")]
    index = served(sim.data, fixed).files[INDEX]
    assert "| AAPL | none yet | | |" in index


def test_a_bad_recorded_set_is_refused(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    dossier = store_dossier(data, "AAPL", START, Researcher(1, "sonnet", "medium"), "# AAPL\n")
    good = {
        "as_of": "2026-11-30T21:16:00Z",
        "max_age": "7d",
        "dossiers": [{"subject": "AAPL", "dossier": dossier.pointer, "age": "41m"}],
    }
    assert served(data, good).files["AAPL.md"].endswith("# AAPL\n")
    for bad in (
        {**good, "as_of": "later"},
        {key: value for key, value in good.items() if key != "dossiers"},
        {**good, "dossiers": [{"subject": "MSFT", "dossier": dossier.pointer, "age": "1s"}]},
        {**good, "dossiers": [{"subject": "AAPL", "dossier": "dossiers/x.jsonl:1", "age": "1s"}]},
    ):
        with pytest.raises(LedgerError, match="bad research set"):
            served(data, bad)


def test_a_refused_researcher_stores_no_dossier_and_records_the_reason(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(claim="2026-10"))
    sim = simulate(tmp_path, data_dir)
    sim.step()
    fixed = research_set(sim, 1)
    for refresh in fixed["refreshes"]:
        assert (refresh["outcome"], refresh["dossier"], refresh["attempts"]) == ("refused", None, 1)
        assert refresh["error"] == (
            "refused by the cutoff guard: the model claude-sonnet-5-5 claims a cutoff of"
            " 2026-10, later than its published 2026-06; refused at 2026-11-30T21:15:00Z"
        )
        (session,) = refresh["sessions"]
        assert (session["model"], session["outcome"]) == ("claude-sonnet-5-5", "refused")
        transcript = read_transcript(sim.data, session["transcript"])
        assert transcript["refusal"] == refresh["error"].removeprefix(
            "refused by the cutoff guard: "
        )
    assert set(pointers(sim, 1).values()) == {None}
    assert list((sim.data.root / "dossiers").glob("*.jsonl")) == []
    # Asked once for the four concurrent researchers, then read from the cache.
    assert fake.claims() == ["claude-sonnet-5-5"]
