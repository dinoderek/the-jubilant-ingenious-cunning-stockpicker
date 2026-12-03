"""The tokens metric: sessions and tokens per tick, by picker run and for research."""

from pathlib import Path

from stockpicker.core.datadir import DataDir
from stockpicker.ledger.store import Ledger
from stockpicker.report.history import load_histories
from stockpicker.report.tokens import HEADER, NOTE, tokens
from tests.stockpicker.report.scripted import PICKER, record_script


def test_tokens_per_tick_then_totals(data_dir: Path) -> None:
    histories = {h.name: h for h in load_histories(record_script(Ledger(DataDir(data_dir))))}
    table = tokens(histories["mvp"])
    assert table is not None
    assert (table.title, table.header, table.notes, table.labels) == ("tokens", HEADER, (NOTE,), 2)
    assert table.rows == (
        ("2026-12-01T21:15:00Z", PICKER, "1", "100", "20", "300", "1,000"),
        ("2026-12-01T21:15:00Z", "research", "3", "110", "1,100", "10", "5"),
        ("2026-12-02T21:15:00Z", PICKER, "2", "200", "40", "0", "2,000"),
        ("2026-12-03T21:15:00Z", PICKER, "1", "10", "5", "0", "0"),
        ("total", PICKER, "4", "310", "65", "300", "3,000"),
        ("total", "research", "3", "110", "1,100", "10", "5"),
    )
    assert tokens(histories["other"]) is None
