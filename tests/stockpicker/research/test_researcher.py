"""The researcher: its lean launch with web tools, its template, and its retries, against
the fake `claude`."""

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.config import Agent
from stockpicker.core.datadir import DataDir
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.pickers.session import Outcome
from stockpicker.research.dossiers import MARKET
from stockpicker.research.researcher import (
    MISSING,
    PROMPT_VERSION,
    TOOLS,
    Attempt,
    Job,
    check,
    prompt,
    research,
    research_command,
    researcher,
    template,
)
from tests.stockpicker.pickers.fake_claude_install import Settings, install

NOW = datetime(2026, 12, 1, 21, 16, tzinfo=UTC)
AGENT = Agent("sonnet", "medium", timedelta(minutes=15), 1)


def test_the_launch_is_lean_with_web_search_web_fetch_and_file_writing_only() -> None:
    argv = research_command(AGENT, "AAPL", NOW)
    allowed = ",".join(TOOLS)
    assert TOOLS == ("WebSearch", "WebFetch", "Write")
    assert argv[argv.index("--tools") + 1] == allowed
    assert argv[argv.index("--allowedTools") + 1] == allowed
    assert argv[argv.index("--print") + 1] == prompt("AAPL", NOW)
    assert argv[argv.index("--model") + 1 :][:3] == ["sonnet", "--effort", "medium"]
    for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert researcher(AGENT).to_data() == {
        "prompt_version": PROMPT_VERSION,
        "model": "sonnet",
        "effort": "medium",
    }


def test_the_prompt_holds_the_time_and_the_subjects_template() -> None:
    text = prompt("AAPL", NOW)
    assert "It is now 2026-12-01T21:16:00Z." in text
    assert "trades as AAPL" in text
    assert text.endswith(template("AAPL"))
    assert template("AAPL").startswith("# AAPL\n\n## Business\n\n")
    assert template(MARKET).startswith("# Market overview\n\n## Indices and breadth\n\n")
    assert "US stock market as a whole" in prompt(MARKET, NOW)


def filled(subject: str) -> str:
    return template(subject).replace("\n\n", "\n\n- a fact\n\n")


@pytest.mark.parametrize(
    ("text", "problems"),
    [
        (filled("AAPL"), ()),
        (None, (MISSING,)),
        ("  \n", (MISSING,)),
        (filled("MSFT"), ("dossier.md does not start with '# AAPL'",)),
        ("Notes first.\n" + filled("AAPL"), ()),
        (
            filled("AAPL").replace("## Business\n", "## Company\n"),
            ("dossier.md lacks the heading '## Business', in order",),
        ),
    ],
    ids=["filled", "missing", "blank", "other-title", "preamble", "renamed-heading"],
)
def test_a_dossier_must_keep_the_templates_title_and_headings(
    text: str | None, problems: tuple[str, ...]
) -> None:
    assert check(text, "AAPL") == problems


def test_a_heading_out_of_order_is_a_problem() -> None:
    text = filled(MARKET)
    moved = text.replace("## Sources\n", "").replace(
        "# Market overview\n", "# Market overview\n\n## Sources\n"
    )
    assert check(moved, MARKET) == ("dossier.md lacks the heading '## Sources', in order",)
    assert check(text, MARKET) == ()


def guard() -> CutoffGuard:
    return CutoffGuard(DataDir(Path(os.environ["STOCKPICKER_DATA"])), NOW)


def run(
    subject: str = "AAPL", retries: int = 1, halted: threading.Event | None = None
) -> list[Attempt]:
    job = Job(subject, NOW, Agent("sonnet", "medium", timedelta(seconds=20), retries))
    return research(job, halted or threading.Event(), guard())


def test_a_session_that_writes_a_good_dossier_is_the_only_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    (attempt,) = run()
    assert attempt.result.outcome is Outcome.OK
    assert attempt.dossier is not None
    assert check(attempt.dossier, "AAPL") == ()
    assert attempt.argv == research_command(
        Agent("sonnet", "medium", timedelta(seconds=20), 1), "AAPL", NOW
    )
    assert fake.researched() == [("AAPL", "dossier")]
    assert fake.calls() == []


@pytest.mark.parametrize("failure", ["crash", "bad", "binary", "linked"])
def test_a_failed_session_is_tried_again_within_the_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    install(tmp_path, monkeypatch, "ok", research=f"AAPL={failure},dossier")
    first, second = run()
    assert first.dossier is None
    assert second.dossier is not None
    if failure == "bad":
        sections = (
            "Business",
            "Recent developments",
            "Results and guidance",
            "Valuation and market view",
            "Risks and catalysts",
            "Sources",
        )
        assert first.problems == tuple(
            f"dossier.md lacks the heading '## {h}', in order" for h in sections
        )
    elif failure == "crash":
        assert (first.result.outcome, first.problems) == (Outcome.CRASH, ())
    else:
        assert (first.result.outcome, first.problems) == (Outcome.OK, (MISSING,))


def test_a_session_past_its_timeout_is_killed_and_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "ok", research="AAPL=hang,dossier")
    job = Job("AAPL", NOW, Agent("sonnet", "medium", timedelta(seconds=1), 1))
    first, second = research(job, threading.Event(), guard())
    assert (first.result.outcome, first.result.exit, first.dossier) == (Outcome.TIMEOUT, None, None)
    assert second.dossier is not None


def test_retries_run_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, monkeypatch, "ok", research="AAPL=crash")
    attempts = run(retries=2)
    assert [a.result.outcome for a in attempts] == [Outcome.CRASH] * 3
    assert all(a.dossier is None for a in attempts)


def test_the_usage_limit_halts_every_researcher_without_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", research="AAPL=usage-limit")
    halted = threading.Event()
    (attempt,) = run(retries=3, halted=halted)
    assert attempt.result.outcome is Outcome.USAGE_LIMIT
    assert halted.is_set()
    assert run("MSFT", halted=halted) == []
    assert fake.researched() == [("AAPL", "usage-limit")]


def test_a_refused_session_stops_the_subject_with_no_retry_and_no_dossier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(model="claude-unknown-1"))
    halted = threading.Event()
    (attempt,) = run(retries=3, halted=halted)
    result = attempt.result
    assert (result.outcome, result.model, attempt.dossier) == (
        Outcome.REFUSED,
        "claude-unknown-1",
        None,
    )
    assert result.refusal == "the model claude-unknown-1 is not in the cutoff table"
    assert not halted.is_set()
    assert fake.researched() == [("AAPL", "dossier")]
