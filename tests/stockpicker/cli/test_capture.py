import io
from datetime import timedelta
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.capture import capture_command
from stockpicker.core.calendar import TradingCalendar
from stockpicker.core.datadir import DataDir
from stockpicker.core.records import read_csv, read_jsonl
from stockpicker.core.types import Symbol
from stockpicker.data.capture import Pacing
from stockpicker.data.store import MarketStore
from tests.stockpicker.data.fakes import (
    CLOSE_01,
    CLOSE_02,
    CLOSE_24,
    CLOSE_25,
    CLOSE_27,
    CLOSE_30,
    FakeSource,
    FakeTime,
    bar,
    history,
)
from tests.stockpicker.runner.simulated import write_universe

NOW = CLOSE_02 + timedelta(minutes=15)
CLOSES = (CLOSE_24, CLOSE_25, CLOSE_27, CLOSE_30, CLOSE_01, CLOSE_02)


def universes(root: Path) -> Path:
    """A universes directory holding `sim`, of AAPL and MSFT, retrying twice with no
    waiting between retries."""
    directory = root / "universes"
    written = write_universe(directory, members={"AAPL": "", "MSFT": ""})
    settings = written / "universe.toml"
    text = settings.read_text(encoding="utf-8").replace("retries = 0", "retries = 2", 1)
    settings.write_text(text, encoding="utf-8")
    return directory


class Harness:
    """`sp capture` wired to a fake source and a fake clock."""

    def __init__(self, source: FakeSource):
        self.source = source
        self.clock = FakeTime(NOW)
        self.calendars: list[TradingCalendar] = []

    def factory(self, calendar: TradingCalendar) -> FakeSource:
        self.calendars.append(calendar)
        return self.source

    def run(self, *args: str) -> tuple[int, str]:
        command = capture_command(self.factory, Pacing(self.clock.now, self.clock.sleep))
        out = io.StringIO()
        return main(["capture", *args], commands=(command,), out=out), out.getvalue()


def full_source(*dropped: set[Symbol]) -> FakeSource:
    bars = [bar(close, str(10 + n)) for n, close in enumerate(CLOSES)]
    return FakeSource({Symbol(s): history(*bars) for s in ("AAPL", "MSFT")}, drops=dropped)


def test_capture_writes_bars_with_fetch_times_into_the_data_directory(
    tmp_path: Path, data_dir: Path
) -> None:
    harness = Harness(full_source())
    code, out = harness.run("--universes", str(universes(tmp_path)))
    assert code == 0
    # An empty store starts at the universe's 30-day lookback.
    assert out.splitlines() == [
        "sim: 2 symbols from fake since 2026-11-02T21:15:00Z, 1 attempt",
        "  wrote 12 bars and 0 corporate actions; rejected 0 rows",
        "  missing: none",
    ]
    rows = list(read_csv(DataDir(data_dir).partition_path("bars", NOW)))
    assert {row["fetch_time"] for row in rows} == {"2026-12-02T21:15:00Z"}
    assert [row["symbol"] for row in rows] == ["AAPL"] * 6 + ["MSFT"] * 6
    (record,) = read_jsonl(DataDir(data_dir).partition_path("captures", NOW))
    assert record["symbols"] == ["AAPL", "MSFT"]


def test_a_backfill_from_a_start_time_then_a_repeat_capture(tmp_path: Path, data_dir: Path) -> None:
    root = universes(tmp_path)
    harness = Harness(full_source())
    code, out = harness.run("--universes", str(root), "--start", "2026-11-24T00:00:00Z")
    assert code == 0
    assert "since 2026-11-24T00:00:00Z" in out
    assert "wrote 12 bars" in out
    assert harness.calendars[0].covers_from < CLOSE_24
    store = MarketStore(DataDir(data_dir))
    assert [b.event_time for b in store.bars(Symbol("AAPL"), NOW)] == list(CLOSES)
    # Without a start it resumes from the newest stored bar; nothing new is written.
    harness.clock.current = NOW + timedelta(hours=1)
    code, out = harness.run("--universes", str(root))
    assert code == 0
    assert "since 2026-12-02T21:00:00Z" in out
    assert "wrote 0 bars" in out
    assert len(store.bars(Symbol("AAPL"), harness.clock.current)) == 6


def test_symbols_still_missing_are_reported_and_fail_the_command(
    tmp_path: Path, data_dir: Path
) -> None:
    harness = Harness(full_source({Symbol("MSFT")}, {Symbol("MSFT")}, {Symbol("MSFT")}))
    code, out = harness.run("--universes", str(universes(tmp_path)), "--universe", "sim")
    assert code == 1
    assert "3 attempts" in out
    assert "missing (no bar for the session closing 2026-12-02T21:00:00Z): MSFT" in out
    (record,) = read_jsonl(DataDir(data_dir).partition_path("captures", NOW))
    assert record["missing"] == ["MSFT"]
    assert harness.clock.sleeps == [0.0, 0.0]


def test_an_unknown_universe_is_an_error(tmp_path: Path) -> None:
    code, out = Harness(full_source()).run(
        "--universes", str(universes(tmp_path)), "--universe", "nope"
    )
    assert code == 2
    assert "no universe 'nope'" in out
    assert "have sim" in out


def test_a_universe_not_yet_valid_is_an_error(tmp_path: Path) -> None:
    harness = Harness(full_source())
    harness.clock.current = NOW.replace(year=2026, month=9)
    code, out = harness.run("--universes", str(universes(tmp_path)))
    assert code == 2
    assert out.startswith("sp capture: ")


def test_a_start_that_is_not_a_utc_instant_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exited:
        Harness(full_source()).run("--start", "2026-11-24")
    assert exited.value.code == 2


def test_sp_lists_the_capture_command() -> None:
    out = io.StringIO()
    main([], out=out)
    assert "capture" in out.getvalue()
