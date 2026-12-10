"""The cutoff guard: its table, its rule, and the claimed cutoff asked once per model."""

import os
import subprocess
import sys
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.core.tomltable import ConfigError
from stockpicker.ledger.filed import FiledError, file_record
from stockpicker.pickers.cutoff import (
    CLAIM_PROMPT,
    CLAUDE,
    CODEX,
    TABLE,
    Claim,
    CutoffGuard,
    CutoffTable,
    Published,
    ask_claim,
    cached_claim,
    claim_for,
    claimed_month,
    load_table,
    month_end,
    refusal,
)
from stockpicker.pickers.session import command
from tests.conftest import REPO
from tests.stockpicker.pickers.fake_claude_install import Settings, install

SOURCE = "https://example.com/models"
TABLE_ROWS = CutoffTable(
    timedelta(days=30),
    {(provider, "m-1"): Published(date(2026, 6, 1), SOURCE) for provider in (CLAUDE, CODEX)},
)
# The cutoff month ends on 2026-07-01; thirty days on is the earliest instant, refused.
EARLIEST = datetime(2026, 7, 31, tzinfo=UTC)
LATER = EARLIEST + timedelta(seconds=1)
SONNET = "claude-sonnet-5-5"


def test_the_repo_table_holds_every_model_the_configs_name_with_a_source() -> None:
    table = load_table()
    assert TABLE.parent == REPO / "src" / "stockpicker" / "pickers"
    assert table.margin == timedelta(days=30)
    assert {key: value.cutoff for key, value in table.models.items()} == {
        (CLAUDE, SONNET): date(2026, 6, 1),
        (CLAUDE, "claude-haiku-5-5"): date(2026, 6, 1),
        (CODEX, "gpt-6-luna"): date(2026, 5, 1),
    }
    assert all(published.source.startswith("https://") for published in table.models.values())


@pytest.mark.parametrize(
    ("instant", "claimed", "reason"),
    [
        (LATER, None, None),
        (
            EARLIEST,
            None,
            "the model m-1 has a published cutoff of 2026-06, so with the margin it runs"
            " only after 2026-07-31T00:00:00Z, not at 2026-07-31T00:00:00Z",
        ),
        (
            datetime(2026, 6, 15, tzinfo=UTC),
            None,
            "the model m-1 has a published cutoff of 2026-06, so with the margin it runs"
            " only after 2026-07-31T00:00:00Z, not at 2026-06-15T00:00:00Z",
        ),
        (
            LATER,
            date(2026, 7, 1),
            "the model m-1 claims a cutoff of 2026-07, later than its published 2026-06;"
            " refused at 2026-07-31T00:00:01Z",
        ),
        (LATER, date(2026, 6, 1), None),
        (LATER, date(2025, 1, 1), None),
    ],
    ids=["later", "exactly-at", "earlier", "later-claim", "same-claim", "earlier-claim"],
)
def test_the_rule(instant: datetime, claimed: date | None, reason: str | None) -> None:
    assert refusal("m-1", instant, TABLE_ROWS, claimed) == reason


def test_an_unknown_model_is_refused_whatever_the_instant() -> None:
    far = datetime(2099, 1, 1, tzinfo=UTC)
    assert refusal("m-2", far, TABLE_ROWS) == "the model m-2 is not in the cutoff table"


def test_codex_admission_requires_the_model_for_its_provider_and_respects_the_margin() -> None:
    assert refusal("", LATER, TABLE_ROWS, provider=CODEX) == "no model ID was supplied for codex"
    assert refusal(SONNET, LATER, load_table(), provider=CODEX) == (
        f"the model codex/{SONNET} is not in the cutoff table"
    )
    assert refusal("m-1", EARLIEST, TABLE_ROWS, provider=CODEX) is not None
    first = EARLIEST + timedelta(microseconds=1)
    assert refusal("m-1", first, TABLE_ROWS, provider=CODEX) is None
    assert "later than its published" in (
        refusal("m-1", first, TABLE_ROWS, date(2026, 7, 1), provider=CODEX) or ""
    )


def test_a_month_ends_when_the_next_one_starts() -> None:
    assert month_end(date(2026, 6, 1)) == datetime(2026, 7, 1, tzinfo=UTC)
    assert month_end(date(2026, 12, 1)) == datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("answer", "month"),
    [
        ("2026-06", date(2026, 6, 1)),
        ("My training data runs to 2025-13, I mean 2026-01.", date(2026, 1, 1)),
        ("0000-06", None),
        ("2026-13", None),
        ("early 2026", None),
        ("", None),
    ],
)
def test_the_claim_is_the_first_valid_month_in_the_answer(answer: str, month: date | None) -> None:
    assert claimed_month(answer) == month


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('margin = "30d"\n', "models: missing"),
        ('margin = "30d"\n[[models]]\nid = "a"\ncutoff = "2026-6"\nsource = "s"\n', "YYYY-MM"),
        (
            'margin = "30d"\n[[models]]\nid = "a"\ncutoff = "2026-06"\nsource = "s"\n'
            '[[models]]\nid = "a"\ncutoff = "2026-06"\nsource = "s"\n',
            "'a' is listed twice",
        ),
        (
            'margin = "30d"\n[[models]]\nid = "a"\ncutoff = "2026-06"\nsource = "s"\nalias = "x"\n',
            r"models\[0\]\.alias: unknown key",
        ),
        ("margin = [\n", "cannot read"),
        (
            'margin = "30d"\n[[models]]\nid = "a"\ncutoff = "2026-06"\nsource = "s"\n'
            'provider = "other"\n',
            r"models\[0\]\.provider: expected one of claude, codex",
        ),
    ],
    ids=["no-models", "bad-month", "twice", "unknown-key", "not-toml", "unknown-provider"],
)
def test_the_table_loads_strictly(tmp_path: Path, text: str, problem: str) -> None:
    path = tmp_path / "models.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=problem):
        load_table(path)


def test_the_claim_is_asked_by_exact_id_in_a_session_with_no_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(claim="2026-05"))
    assert ask_claim(SONNET) == Claim(date(2026, 5, 1), "2026-05")
    assert fake.claims() == [SONNET]
    argv = command(SONNET, "low", prompt=CLAIM_PROMPT, tools=())
    assert argv[argv.index("--tools") + 1] == argv[argv.index("--allowedTools") + 1] == ""


def test_a_claim_answered_by_another_model_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, monkeypatch, "ok", settings=Settings(model="claude-other"))
    claim = ask_claim(SONNET)
    assert (claim.month, claim.failure) == (None, f"asked {SONNET}, but claude-other answered")


def test_a_claim_session_that_fails_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert ask_claim(SONNET).failure == "the session ended: crash"


def guard(data_dir: Path) -> CutoffGuard:
    return CutoffGuard(DataDir(data_dir), LATER + timedelta(days=200))


def test_the_claim_is_asked_once_and_then_read_from_the_cache_across_processes(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok")
    asked = (
        "from datetime import UTC, datetime; from pathlib import Path; "
        "from stockpicker.core.datadir import DataDir; "
        "from stockpicker.pickers.cutoff import CutoffGuard; "
        f"print(CutoffGuard(DataDir(Path({str(data_dir)!r})),"
        f" datetime(2027, 3, 1, tzinfo=UTC))({SONNET!r}))"
    )
    done = subprocess.run(
        [sys.executable, "-c", asked],
        cwd=REPO,
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "None\n", "")
    assert fake.claims() == [SONNET]
    assert cached_claim(DataDir(data_dir), SONNET) == date(2026, 6, 1)
    # A fresh guard in this process reads the other process's answer.
    assert guard(data_dir)(SONNET) is None
    assert fake.claims() == [SONNET]


@pytest.mark.parametrize("provider", [CLAUDE, CODEX])
def test_concurrent_sessions_ask_once(data_dir: Path, provider: str) -> None:
    asked: list[str] = []
    data = DataDir(data_dir)
    started = threading.Barrier(4)

    def ask(model: str) -> Claim:
        asked.append(model)
        return Claim(date(2026, 6, 1), "2026-06")

    def probe() -> None:
        started.wait()
        claim_for(data, SONNET, LATER, ask, provider=provider)

    threads = [threading.Thread(target=probe) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert asked == [SONNET]
    assert claim_for(data, SONNET, LATER, ask, provider=provider) == Claim(date(2026, 6, 1), "")


def test_legacy_claude_and_codex_with_the_same_id_use_separate_claims(data_dir: Path) -> None:
    data = DataDir(data_dir)
    file_record(data, "claims", LATER, {"schema": 1, "model": "m-1", "claimed": "2026-05"})
    asked = []

    def ask(model: str) -> Claim:
        asked.append(model)
        return Claim(date(2026, 7, 1), "2026-07")

    judge = CutoffGuard(data, LATER, TABLE_ROWS, ask)
    assert judge("m-1") is None
    assert asked == []
    assert "later than its published" in (judge.codex("m-1") or "")
    assert asked == ["m-1"]
    assert cached_claim(data, "m-1", provider=CODEX) == date(2026, 7, 1)
    assert cached_claim(data, "m-1") == date(2026, 5, 1)


def test_an_answer_with_no_month_refuses_and_is_asked_again_by_a_new_guard(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install(tmp_path, monkeypatch, "ok", settings=Settings(claim="I cannot say."))
    expected = f"the model {SONNET} named no cutoff month as YYYY-MM: 'I cannot say.'"
    assert guard(data_dir)(SONNET) == expected
    assert guard(data_dir)(SONNET) == expected
    assert fake.claims() == [SONNET, SONNET]
    assert cached_claim(DataDir(data_dir), SONNET) is None


def test_a_failed_question_refuses_and_caches_nothing(data_dir: Path) -> None:
    def fails(_: str) -> Claim:
        return Claim(None, "", "the session ended: timeout")

    refused = CutoffGuard(DataDir(data_dir), LATER, ask=fails)(SONNET)
    assert refused == f"could not verify the model {SONNET}'s cutoff: the session ended: timeout"
    assert cached_claim(DataDir(data_dir), SONNET) is None


def test_the_table_refuses_before_any_question(data_dir: Path) -> None:
    def never(model: str) -> Claim:
        raise AssertionError(f"asked {model}")

    early = datetime(2026, 7, 1, tzinfo=UTC)
    assert CutoffGuard(DataDir(data_dir), early, ask=never)(SONNET) is not None
    assert CutoffGuard(DataDir(data_dir), LATER, ask=never)("claude-unknown") is not None


def test_a_guard_remembers_a_claim_it_could_not_have(data_dir: Path) -> None:
    asked: list[str] = []

    def fails(model: str) -> Claim:
        asked.append(model)
        return Claim(None, "", "the session ended: crash")

    judge = CutoffGuard(DataDir(data_dir), LATER, ask=fails)
    assert judge(SONNET) == judge(SONNET) is not None
    assert asked == [SONNET]
    # A new guard, as at the next tick, asks again.
    assert CutoffGuard(DataDir(data_dir), LATER, ask=fails)(SONNET) is not None
    assert asked == [SONNET, SONNET]


def test_a_broken_cached_claim_names_its_record(data_dir: Path) -> None:
    data = DataDir(data_dir)
    file_record(data, "claims", LATER, {"schema": 1, "model": SONNET, "claimed": "June"})
    with pytest.raises(FiledError, match=r"claims/\d+\.jsonl:1: not a claim: .*June"):
        cached_claim(data, SONNET)
    assert "not a claim" in (guard(data_dir)(SONNET) or "")


def test_a_torn_cache_refuses_work_and_names_the_record(data_dir: Path) -> None:
    data = DataDir(data_dir)
    partition = data.partition_path("claims", LATER)
    partition.parent.mkdir()
    partition.write_text('{"schema":', encoding="utf-8")
    judge = CutoffGuard(data, LATER, TABLE_ROWS)
    reason = judge.codex("m-1")
    assert reason is not None
    assert f"{partition}:1: not valid JSON" in reason
    partition.unlink()
    assert judge.codex("m-1") == reason


def test_sessions_a_guard_judges_at_once_wait_for_one_failed_question(data_dir: Path) -> None:
    asked: list[str] = []
    started = threading.Barrier(4)

    def fails(model: str) -> Claim:
        asked.append(model)
        return Claim(None, "", "the session ended: crash")

    judge = CutoffGuard(DataDir(data_dir), LATER, ask=fails)
    verdicts: list[str | None] = []

    def judged() -> None:
        started.wait()
        verdicts.append(judge(SONNET))

    threads = [threading.Thread(target=judged) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert asked == [SONNET]
    assert len(set(verdicts)) == 1
    assert verdicts[0] is not None
