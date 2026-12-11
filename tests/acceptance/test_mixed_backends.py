"""CLI acceptance on synthetic market data and the two offline model transports."""

import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.filed import read_transcript
from stockpicker.research.toolcalls import tool_calls
from tests.acceptance.conftest import World
from tests.acceptance.test_review_evidence import output, outputs
from tests.acceptance.world import at, fills, opening, packages, run_of, shown
from tests.stockpicker.cli.run_harness import (
    AFTER_CUTOFF,
    AFTER_OPEN,
    BEFORE_CUTOFF,
    Harness,
    Result,
    Setup,
)
from tests.stockpicker.pickers.fake_claude_install import Settings
from tests.stockpicker.pickers.fake_codex_install import requests
from tests.stockpicker.research.codex_research import MODEL, fetch, product, review, setup
from tests.stockpicker.runner.simulated import (
    AAPL,
    BASELINES,
    CODEX_PICKER,
    NO_PICKERS,
    OPENS,
    PICKER,
    TICKS,
)

DAY = TICKS[1] - TICKS[0]
INDEX = BASELINES.split("[baselines.random]")[0]
TWO_TICKS = ("--from", at(BEFORE_CUTOFF - timedelta(minutes=1)), "--to", at(AFTER_OPEN + DAY))
ONE_TICK = ("--from", at(BEFORE_CUTOFF), "--to", at(AFTER_OPEN))


def select_role(path: Path, role: str, settings: str, *, codex_model: bool = False) -> None:
    text = path.read_text(encoding="utf-8")
    header = f"[research.{role}]\n"
    before, after = text.split(header, 1)
    if codex_model:
        after = after.replace('"sonnet"', f'"{MODEL}"', 1).replace('"medium"', '"low"', 1)
    path.write_text(before + header + settings + after, encoding="utf-8")


def passed(result: Result) -> list[str]:
    assert result.code == 0, result.err
    return result.out


def launched(cli: Path) -> Counter[str]:
    roles = {
        frozenset(): "claim",
        frozenset({"Read", "Write"}): "picker",
        frozenset({"WebFetch", "WebSearch", "Write"}): "research",
        frozenset({"Read", "WebFetch", "Write"}): "review",
    }
    sent = requests(cli)
    counts = Counter(
        roles[frozenset(tool["name"] for tool in req["params"]["dynamicTools"])]
        for req in sent
        if req.get("method") == "thread/start"
    )
    assert counts.total() == sum(req.get("method") == "initialize" for req in sent)
    return counts


def row(harness: Harness, run: str, tick: int, step: str) -> dict[str, Any]:
    (event,) = [e.data for e in harness.events(run) if (e.tick, e.step) == (tick, step)]
    return dict(event)


def codex_reads(harness: Harness, session: dict[str, Any]) -> dict[str, str | None]:
    transcript = read_transcript(DataDir(harness.data), session["transcript"])
    return {
        call.input["path"]: call.result
        for call in tool_calls(transcript["events"])
        if call.name == "Read" and not call.error
    }


def assert_unchanged(harness: Harness, cli: Path, args: tuple[str, ...] = ()) -> None:
    files, claude, codex = harness.files(), harness.sessions(), requests(cli)
    market = len(harness.market.bars.calls), len(harness.market.opens.calls)
    assert passed(harness.run(*args))[-1] == "nothing to do"
    assert harness.files() == files
    assert harness.sessions() == claude
    assert requests(cli) == codex
    assert (len(harness.market.bars.calls), len(harness.market.opens.calls)) == market


@pytest.fixture
def mixed(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Harness, Path]:
    harness = world(
        Setup(
            pickers=PICKER + CODEX_PICKER,
            baselines=INDEX,
            members={AAPL: ""},
            research="AAPL ticker feed=product,flagged",
        )
    )
    path = harness.universe / "universe.toml"
    select_role(path, "market_feed", 'backend = "codex"\n', codex_model=True)
    select_role(path, "reviewer", "sample_one_in = 1000000\n")
    cli = tmp_path / "codex"
    setup(
        cli,
        monkeypatch,
        {"research: Market feed": [[fetch(), product(tick)] for tick in TICKS[:2]]},
        scenario="mixed",
    )
    (cli / "picker-plan").write_text("invalid,ok,invalid,bad-shape", encoding="utf-8")
    return harness, cli


def test_collect_decide_fill_and_replay_a_mixed_experiment(mixed: tuple[Harness, Path]) -> None:
    harness, cli = mixed
    package_ids = []
    for number, offset in enumerate((timedelta(), DAY), 1):
        passed(harness.at(BEFORE_CUTOFF + offset).run())
        decision = harness.at(AFTER_CUTOFF + offset).run()
        assert "3 decided, not yet filled" in passed(decision)[-1]
        (package,) = packages(decision)
        package_ids.append(package)
        assert shown(harness, package)["package"] == package
        assert passed(harness.sp("package", "show", package))[-1] == "fill prices: not saved yet"
        counts = harness.sessions(), requests(cli)
        assert "3 filled" in passed(harness.at(AFTER_OPEN + offset).run())[-1]
        assert (harness.sessions(), requests(cli)) == counts
        assert_unchanged(harness, cli)
        for run in harness.runs():
            assert row(harness, run, number, "package")["package"] == package
    assert launched(cli) == {"claim": 1, "research": 2, "picker": 4}
    assert harness.sessions() == (2, 4, 6, 1)
    assert_research(harness)
    codex = run_of(harness, "codex")
    claude = run_of(harness, "lean")
    assert row(harness, claude, 0, "run")["picker"] == "lean-ca56a211"
    assert_decisions(harness, codex)
    assert_report(harness, codex, claude)
    assert_replay(harness, cli, package_ids)


def assert_research(harness: Harness) -> None:
    market = [output(harness, "market_feed", "market", tick) for tick in (1, 2)]
    for saved in market:
        assert saved["outcome"] == "saved"
        assert [(s["purpose"], s.get("provider", "claude")) for s in saved["sessions"]] == [
            ("research", "codex"),
            ("review", "claude"),
        ]
    assert {v["checked"] for v in market[0]["verdicts"]} == {"record"}
    assert {(v["checked"], v["verified"]) for v in market[1]["verdicts"]} == {
        ("verified", at(TICKS[0]))
    }
    original, rewrite = [output(harness, "company_file", AAPL, tick) for tick in (1, 2)]
    assert original["outcome"] == rewrite["outcome"] == "saved"
    assert rewrite["trigger"] == "the ticker feed flags it: fake: results are out."


def assert_decisions(harness: Harness, run: str) -> None:
    calls = harness.claude.calls()
    for tick, call in enumerate(calls, 1):
        decision, repair = row(harness, run, tick, "session")["sessions"]
        assert (decision["purpose"], repair["purpose"]) == ("decide", "repair")
        reads = codex_reads(harness, decision)
        assert reads["research/contents.md"] == call["research"]["contents.md"]
        assert reads["prices/summary.csv"] == call["price_files"]["summary.csv"]
        opening_price = OPENS[opening(TICKS[tick - 1])][AAPL]
        assert Decimal(call["prices"][AAPL]) != opening_price
        bad = codex_reads(harness, repair)["orders.json"]
        assert bad is not None
        assert json.loads(bad)["orders"][0]["weight"] == "0.9"
        assert reads["notes.md"] == ("" if tick == 1 else "ok notes\n")
    events = harness.events(run)
    fill = fills(events, 1)[AAPL]
    assert Decimal(fill.data["price"]) == OPENS[opening(TICKS[0])][AAPL]
    assert row(harness, run, 1, "execution")["session_open"] == at(opening(TICKS[0]))
    assert fills(events, 2) == {}
    held = row(harness, run, 2, "orders")
    assert held["error"]
    assert held["notes"] == "ok notes\n"
    assert f"  error: {held['error']}" in passed(harness.sp("tick", "show", run, "2"))
    assert any(line.startswith("  AAPL ") for line in passed(harness.sp("state", run)))


def raw_counts(harness: Harness, session: dict[str, Any]) -> tuple[int, int, int | None, int]:
    transcript = read_transcript(DataDir(harness.data), session["transcript"])
    assert session["tokens"] == transcript["tokens"]
    if transcript.get("requested_model") == MODEL:
        [raw] = [
            e["params"]["tokenUsage"]["total"]
            for e in transcript["events"]
            if e.get("method") == "thread/tokenUsage/updated"
        ]
        return (
            raw["inputTokens"] - raw["cachedInputTokens"],
            raw["outputTokens"],
            None,
            raw["cachedInputTokens"],
        )
    [raw] = [e["usage"] for e in transcript["events"] if e.get("type") == "result"]
    return (
        raw["input_tokens"],
        raw["output_tokens"],
        raw["cache_creation_input_tokens"],
        raw["cache_read_input_tokens"],
    )


def assert_report(harness: Harness, codex: str, claude: str) -> None:
    report = passed(harness.sp("report", "sim"))
    rows = [line.split() for line in report]
    assert "  - means unavailable. Totals sum reported counts." in report
    for run in (codex, claude):
        total = []
        for tick in (1, 2):
            sessions = row(harness, run, tick, "session")["sessions"]
            counts = [raw_counts(harness, s) for s in sessions]
            total.extend(counts)
            assert usage_line(at(TICKS[tick - 1]), run, counts) in rows
        assert usage_line("total", run, total) in rows
    for saved in outputs(harness):
        for session in saved["sessions"]:
            expected = raw_counts(harness, session)
            tokens = session["tokens"]
            assert tuple(
                tokens[k] for k in ("input", "output", "cache_creation", "cache_read")
            ) == (expected)
            assert any(line[-1:] == [session["transcript"]] for line in rows)


def usage_line(label: str, run: str, counts: list[tuple[int, int, int | None, int]]) -> list[str]:
    columns = [[n for n in column if n is not None] for column in zip(*counts, strict=True)]
    return [
        label,
        run,
        str(len(counts)),
        *(f"{sum(column):,}" if column else "-" for column in columns),
    ]


def assert_replay(harness: Harness, cli: Path, package_ids: list[str]) -> None:
    # Explicit Claude keeps the legacy picker, research and reviewer identities on replay.
    config = harness.experiment / "experiment.toml"
    old = config.read_text(encoding="utf-8")
    config.write_text(
        old.replace("[pickers.lean]", '[pickers.lean]\nbackend = "claude"'), encoding="utf-8"
    )
    for role in ("ticker_feed", "company_file", "reviewer"):
        select_role(harness.universe / "universe.toml", role, 'backend = "claude"\n')
    live = harness.runs()
    prior_claude, prior_codex = harness.sessions(), launched(cli)
    market = len(harness.market.bars.calls), len(harness.market.opens.calls)
    (cli / "picker-count").write_text("0", encoding="utf-8")
    assert "packages: 0 collected, 2 reused" in passed(harness.run(*TWO_TICKS))
    assert harness.sessions() == (prior_claude[0] + 2, *prior_claude[1:])
    assert launched(cli) == prior_codex + Counter(picker=4)
    assert (len(harness.market.bars.calls), len(harness.market.opens.calls)) == market
    replayed = set(harness.runs()) - set(live)
    claude_calls = harness.claude.calls()
    assert [call["price_files"] for call in claude_calls[:2]] == [
        call["price_files"] for call in claude_calls[2:]
    ]
    assert [call["research"] for call in claude_calls[:2]] == [
        call["research"] for call in claude_calls[2:]
    ]
    for run in live:
        start = row(harness, run, 0, "run")
        (replay,) = [r for r in replayed if row(harness, r, 0, "run")["picker"] == start["picker"]]
        assert row(harness, replay, 0, "run")["replay"] is True
        assert passed(harness.sp("state", replay))[1:] == passed(harness.sp("state", run))[1:]
        for tick, package in enumerate(package_ids, 1):
            inputs = row(harness, replay, tick, "package")
            assert inputs == {**row(harness, run, tick, "package"), "replay": True}
            assert inputs["package"] == package
            for step in ("orders", "execution"):
                assert row(harness, replay, tick, step) == row(harness, run, tick, step)
            if start["kind"] == "codex":
                decision = row(harness, run, tick, "session")["sessions"][0]
                repeated = row(harness, replay, tick, "session")["sessions"][0]
                live_reads, replay_reads = (codex_reads(harness, s) for s in (decision, repeated))
                for path in ("prices/summary.csv", "research/contents.md", "notes.md"):
                    assert live_reads[path] == replay_reads[path]
    assert_unchanged(harness, cli, TWO_TICKS)


@pytest.mark.parametrize("role", ["market_feed", "reviewer"])
def test_one_backend_setting_changes_only_its_research_work(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    # The fixture Claude reports Sonnet even when the request names the model used
    # for Codex. This keeps the model and effort settings fixed in the edit under test.
    harness = world(
        Setup(
            pickers=NO_PICKERS,
            baselines=INDEX,
            members={AAPL: ""},
            settings=Settings(model="claude-sonnet-5-5"),
        )
    )
    path = harness.universe / "universe.toml"
    select_role(path, role, "", codex_model=True)
    select_role(path, "reviewer", "sample_one_in = 1\n")
    cli = tmp_path / "codex"
    verdict = {
        "source": "confirmed",
        "verdict": "keep",
        "checked": "fetch",
        "agreement": "disagrees",
        "difference": "The fixture page corrected its publisher.",
    }
    setup(
        cli,
        monkeypatch,
        {
            "research: Market feed": [[fetch(), product(TICKS[0])]],
            "review: Market feed": [[fetch(), review([verdict] * 5)]],
            "review: AAPL ticker feed": [[fetch(), review([verdict])]],
        },
    )
    first = harness.at(AFTER_OPEN).run(*ONE_TICK)
    passed(first)
    (original,) = packages(first)
    assert harness.sessions() == (0, 3, 3, 1)
    assert not (cli / "requests.jsonl").exists()
    before = outputs(harness)

    select_role(path, role, 'backend = "codex"\n')
    changed = harness.run(*ONE_TICK)
    passed(changed)
    (new,) = packages(changed)
    previous, updated = shown(harness, original), shown(harness, new)
    assert new != original
    assert previous["research"] != updated["research"]
    assert (previous["universe"], previous["price"]) == (updated["universe"], updated["price"])
    after = outputs(harness)
    assert all(saved in after for saved in before)
    added = [saved for saved in after if saved not in before]
    if role == "market_feed":
        assert [saved["product"] for saved in added] == ["market_feed"]
        assert harness.sessions() == (0, 3, 4, 1)
        assert launched(cli) == {"claim": 1, "research": 1}
    else:
        # Feeds are reviewed again. The current eligible company file stays in use.
        assert {saved["product"] for saved in added} == {"market_feed", "ticker_feed"}
        assert harness.sessions() == (0, 5, 3, 1)
        assert launched(cli) == {"claim": 1, "review": 2}
        assert all(saved["disagreements"] for saved in added)
        assert any(verdict["difference"] in line for line in passed(harness.sp("report")))
    assert all(saved["outcome"] == "saved" for saved in added)
    assert_unchanged(harness, cli, ONE_TICK)


def test_quota_stops_collection_and_a_second_call_resumes(mixed: tuple[Harness, Path]) -> None:
    harness, cli = mixed
    plan = cli / "research-plan.json"
    script = json.loads(plan.read_text(encoding="utf-8"))
    script["research: Market feed"].insert(0, "limit")
    plan.write_text(json.dumps(script), encoding="utf-8")
    passed(harness.at(BEFORE_CUTOFF).run())
    stopped = harness.at(AFTER_CUTOFF).run()
    assert stopped.code == 1
    assert any("usage limit" in line for line in stopped.err)
    assert packages(stopped) == []
    assert all(saved["product"] != "market_feed" for saved in outputs(harness))
    assert launched(cli) == {"claim": 1, "research": 1}

    assert "3 decided, not yet filled" in passed(harness.run())[-1]
    assert "3 filled" in passed(harness.at(AFTER_OPEN).run())[-1]
    assert output(harness, "market_feed", "market", 1)["outcome"] == "saved"
    assert launched(cli) == {"claim": 1, "research": 2, "picker": 2}
    assert_unchanged(harness, cli)


def test_crashed_research_files_a_gap_and_is_reused(mixed: tuple[Harness, Path]) -> None:
    harness, cli = mixed
    plan = {"research: Market feed": ["partial-usage-crash"]}
    (cli / "research-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    done = harness.at(AFTER_OPEN).run(*ONE_TICK)
    passed(done)
    (package,) = packages(done)
    assert any(
        "market_feed" in line and "failed" in line and "crash" in line
        for line in passed(harness.sp("package", "show", package))
    )
    market = output(harness, "market_feed", "market", 1)
    assert market["text"] is None
    assert [(s["purpose"], s["outcome"]) for s in market["sessions"]] == [("research", "crash")] * 2
    run = run_of(harness, "codex")
    decision = row(harness, run, 1, "session")["sessions"][0]
    contents = codex_reads(harness, decision)["research/contents.md"]
    assert contents is not None
    assert "market_feed" in contents
    assert "failed" in contents
    assert_unchanged(harness, cli, ONE_TICK)


@pytest.mark.parametrize(
    ("answer", "reason", "claims"), [("unknown", "no cutoff month", 2), ("2026-06", "published", 1)]
)
def test_refused_codex_claim_never_sends_work(
    mixed: tuple[Harness, Path], answer: str, reason: str, claims: int
) -> None:
    harness, cli = mixed
    (cli / "claim-answer").write_text(answer, encoding="utf-8")
    done = harness.at(AFTER_OPEN).run(*ONE_TICK)
    passed(done)
    (package,) = packages(done)
    assert any(
        "market_feed" in line and "refused" in line and reason in line
        for line in passed(harness.sp("package", "show", package))
    )
    run = run_of(harness, "codex")
    errors = [
        line
        for line in passed(harness.sp("tick", "show", run, "1"))
        if line.startswith("  error: ")
    ]
    (error,) = errors
    assert "refused" in error
    assert reason in error
    assert fills(harness.events(run), 1) == {}
    assert row(harness, run, 1, "orders")["notes"] == ""
    assert fills(harness.events(run_of(harness, "lean")), 1)
    turns = [
        r["params"]["input"][0]["text"] for r in requests(cli) if r.get("method") == "turn/start"
    ]
    assert len(turns) == claims
    assert all(turn.startswith("What is your knowledge cutoff:") for turn in turns)
    assert launched(cli) == {"claim": claims, "research": 1, "picker": 1}
