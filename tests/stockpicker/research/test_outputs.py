from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import LedgerError
from stockpicker.ledger.filed import RESEARCH, FiledError, FiledRecord
from stockpicker.research.citations import NOTHING, Source
from stockpicker.research.outputs import (
    FAILED,
    NOTHING_KEPT,
    SAVED,
    Output,
    OutputKey,
    _output,
    company_file_before,
    company_files,
    current_company_file,
    file_output,
    find_output,
    find_outputs,
    met_bar,
    read_output,
)
from stockpicker.research.products import COMPANY_FILE, TICKER_FEED, Flag

CUTOFF = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
SETTINGS = {"prompt_version": 1, "model": "sonnet", "effort": "high", "sources": ["news"]}
ITEM = "- A fact. [source: news 2026-11-30 https://example.com/a]"


def key(at: datetime = CUTOFF, product: str = COMPANY_FILE, universe: str = "small") -> OutputKey:
    return OutputKey(universe, at, at - timedelta(days=1), product, "AAPL", SETTINGS)


def record(outcome: str = SAVED, **extra: Any) -> dict[str, Any]:
    return {
        "universe_id": "small-00000000",
        "outcome": outcome,
        "error": None,
        "text": "written",
        "sections": [
            {
                "heading": "News",
                "items": [
                    {
                        "text": ITEM,
                        "source": {
                            "kind": "news",
                            "published": "2026-11-30",
                            "url": "https://example.com/a",
                        },
                    }
                ],
            },
            {"heading": "Quiet", "items": []},
            {"heading": "Emptied", "items": []},
        ],
        "drops": [{"section": "Emptied", "text": "- x", "reason": "no source"}],
        "flag": None,
        "trigger": None,
        "bar": [],
        "sessions": [],
        **extra,
    }


def test_an_output_is_filed_once_under_its_key(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    assert find_output(data, key()) is None
    first = file_output(data, key(), record())
    assert first.pointer.startswith(f"{RESEARCH}/")
    assert first.record["schema"] == 7
    assert first.record["instant"] == "2026-12-01T13:30:00Z"
    again = file_output(data, key(), record(outcome=FAILED))
    assert again == first
    assert find_output(data, key()) == first
    since = CUTOFF - timedelta(days=1)
    other = OutputKey("small", CUTOFF, since, COMPANY_FILE, "AAPL", {**SETTINGS, "model": "haiku"})
    assert find_output(data, other) is None
    wider = OutputKey("small", CUTOFF, since - timedelta(days=1), COMPANY_FILE, "AAPL", SETTINGS)
    assert find_output(data, wider) is None


@pytest.mark.parametrize("stored_provider", [{}, {"provider": "claude"}])
def test_claude_output_keys_match_with_or_without_provider_fields(
    tmp_path: Path, stored_provider: dict[str, str]
) -> None:
    data = DataDir(tmp_path)
    reviewer = {"model": "sonnet", "effort": "low"}
    legacy = replace(key(), settings={**SETTINGS, "reviewer": reviewer})
    explicit = replace(
        legacy,
        settings={
            **legacy.settings,
            "provider": "claude",
            "reviewer": {**reviewer, "provider": "claude"},
        },
    )
    stored_key = replace(
        legacy,
        settings={
            **legacy.settings,
            **stored_provider,
            "reviewer": {**reviewer, **stored_provider},
        },
    )
    saved = file_output(data, stored_key, record())
    assert find_output(data, legacy) == find_output(data, explicit) == saved
    assert file_output(data, explicit, record(outcome=FAILED)) == saved
    assert find_outputs(data, legacy.universe, CUTOFF) == [saved]


def test_an_output_renders_its_kept_items_under_the_instant_it_was_assembled_for(
    tmp_path: Path,
) -> None:
    output = file_output(
        DataDir(tmp_path), key(product=TICKER_FEED), record(flag={"update": True, "reason": "why"})
    )
    assert output.render() == (
        "# AAPL ticker feed\n\nAssembled for 2026-12-01T13:30:00Z.\n\n"
        f"## News\n\n{ITEM}\n\n## Quiet\n\n{NOTHING}\n\n## Emptied\n\n{NOTHING_KEPT}\n"
    )
    assert output.flag() == Flag(True, "why")
    assert output.cited()["News"] == (Source("news", "2026-11-30", "https://example.com/a"),)
    assert output.saved


def test_the_current_company_file_is_the_newest_saved_one_at_or_before_the_instant(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    old = file_output(data, key(CUTOFF - timedelta(days=30)), record())
    file_output(data, key(CUTOFF - timedelta(days=2)), record(outcome=FAILED))
    newer = file_output(data, key(CUTOFF - timedelta(days=1)), record())
    file_output(data, key(CUTOFF + timedelta(days=1)), record())
    file_output(data, key(CUTOFF, universe="other"), record())
    file_output(data, key(CUTOFF, product=TICKER_FEED), record())
    assert current_company_file(data, "small", "AAPL", CUTOFF) == newer
    assert current_company_file(data, "small", "AAPL", CUTOFF - timedelta(days=20)) == old
    assert current_company_file(data, "small", "AAPL", CUTOFF - timedelta(days=31)) is None
    assert current_company_file(data, "small", "MSFT", CUTOFF) is None


def test_a_symbols_company_files_are_listed_oldest_first_each_saying_if_it_met_the_bar(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    by_codex = replace(key(CUTOFF - timedelta(days=1)), settings={**SETTINGS, "provider": "codex"})
    newer = file_output(data, by_codex, record(bar=["stale"]))
    old = file_output(data, key(CUTOFF - timedelta(days=5)), record(bar=[]))
    file_output(data, key(CUTOFF + timedelta(days=1)), record(bar=[]))
    assert company_files(data, "small", "AAPL", CUTOFF) == [old, newer]
    assert current_company_file(data, "small", "AAPL", CUTOFF) == newer
    assert company_file_before(data, "small", "AAPL", CUTOFF) == newer
    assert [met_bar(output) for output in (old, newer)] == [True, False]
    assert company_files(data, "small", "AAPL", CUTOFF - timedelta(days=6)) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": 1},
        {"schema": 8},
        {"product": "gossip"},
        {"instant": "yesterday"},
        {"sections": [{"heading": "News"}]},
    ],
)
def test_a_record_that_is_not_an_output_is_refused(bad: dict[str, Any]) -> None:
    good = {"schema": 7, **key().head(), **record()}
    with pytest.raises(LedgerError, match="not a research output"):
        _output(FiledRecord("research/x:1", {**good, **bad}))


def test_a_schema_2_record_without_budgets_or_session_counts_still_loads() -> None:
    session = {"purpose": "research", "round": 1, "outcome": "ok", "tokens": {}}
    old = {"schema": 2, **key().head(), **record(sessions=[session])}
    output = _output(FiledRecord("research/x:1", old))
    assert output.saved
    assert output.record["sessions"] == [session]


def test_a_schema_4_record_without_evidence_or_source_verdicts_still_loads() -> None:
    rounds = [{"items": 1, "dropped": 0, "reviewed": 1}]
    old = {"schema": 4, **key().head(), **record(rounds=rounds, company_file=None)}
    output = _output(FiledRecord("research/x:1", old))
    assert output.saved
    assert "evidence" not in output.record
    assert "verdicts" not in output.record
    assert output.cited()["News"] == (Source("news", "2026-11-30", "https://example.com/a"),)


def test_a_schema_5_record_without_verified_counts_or_instants_still_loads() -> None:
    rounds = [{"items": 1, "dropped": 0, "reviewed": 1, "recorded": 1, "on_record": 1}]
    verdict = {"section": "News", "source": "confirmed", "checked": "record", "verdict": "keep"}
    old = {"schema": 5, **key().head(), **record(rounds=rounds, verdicts=[verdict])}
    output = _output(FiledRecord("research/x:1", old))
    assert output.saved
    assert "verified" not in output.record["rounds"][0]
    assert "verified" not in output.record["verdicts"][0]


def test_a_schema_6_record_without_samples_or_disagreements_still_loads() -> None:
    verdict = {"section": "News", "source": "confirmed", "checked": "record", "verdict": "keep"}
    old = {"schema": 6, **key().head(), **record(verdicts=[{**verdict, "verified": None}])}
    output = _output(FiledRecord("research/x:1", old))
    assert output.saved
    assert "disagreements" not in output.record
    assert "agreement" not in output.record["verdicts"][0]


def test_a_schema_3_record_without_the_company_file_given_still_loads() -> None:
    old = {"schema": 3, **key(product=TICKER_FEED).head(), **record()}
    output = _output(FiledRecord("research/x:1", old))
    assert output.saved
    assert "company_file" not in output.record


def test_a_sections_body_is_what_the_output_serves_under_it() -> None:
    output = Output("research/x:1", {**key().head(), **record()})
    assert output.body("News") == ITEM
    assert output.body("Quiet") == NOTHING
    assert output.body("Emptied") == NOTHING_KEPT
    for heading in ("News", "Quiet", "Emptied"):
        assert f"## {heading}\n\n{output.body(heading)}\n" in output.render()


def test_the_company_file_before_an_instant_leaves_out_one_assembled_at_it(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    assert company_file_before(data, "small", "AAPL", CUTOFF) is None
    old = file_output(data, key(CUTOFF - timedelta(days=30)), record())
    newer = file_output(data, key(CUTOFF - timedelta(days=1)), record())
    file_output(data, key(), record())
    file_output(data, key(CUTOFF + timedelta(days=1)), record())
    assert company_file_before(data, "small", "AAPL", CUTOFF) == newer
    assert company_file_before(data, "small", "AAPL", CUTOFF - timedelta(days=1)) == old
    assert company_file_before(data, "small", "AAPL", CUTOFF - timedelta(days=30)) is None


def test_a_failed_output_has_no_flag() -> None:
    output = Output("research/x:1", {**key().head(), **record(outcome=FAILED)})
    assert output.flag() is None
    assert not output.saved


def test_of_two_company_files_at_one_instant_the_one_filed_last_is_current(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    file_output(data, key(), record())
    other = OutputKey("small", CUTOFF, CUTOFF, COMPANY_FILE, "AAPL", {**SETTINGS, "model": "x"})
    later = file_output(data, other, record())
    assert current_company_file(data, "small", "AAPL", CUTOFF) == later


def test_every_output_of_a_universe_at_an_instant_is_found_in_filing_order(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    first = file_output(data, key(), record())
    other = OutputKey("small", CUTOFF, CUTOFF, COMPANY_FILE, "AAPL", {**SETTINGS, "model": "x"})
    second = file_output(data, other, record(outcome=FAILED))
    feed = file_output(data, key(product=TICKER_FEED), record())
    file_output(data, key(CUTOFF + timedelta(days=1)), record())
    file_output(data, key(universe="other"), record())
    assert find_outputs(data, "small", CUTOFF) == [first, second, feed]
    assert find_outputs(data, "small", CUTOFF - timedelta(days=30)) == []


def test_an_output_is_read_by_its_pointer(tmp_path: Path) -> None:
    data = DataDir(tmp_path)
    filed = file_output(data, key(), record())
    assert read_output(data, filed.pointer) == filed
    with pytest.raises(FiledError, match="no research record"):
        read_output(data, "research/00000000.jsonl:9")
