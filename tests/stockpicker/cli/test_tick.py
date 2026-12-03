"""`sp tick show` against a scripted ledger in the temporary data directory."""

import io
from pathlib import Path

import pytest

from stockpicker.cli import main
from stockpicker.cli.tick import render_tick
from stockpicker.core.datadir import DataDir
from stockpicker.ledger.events import Event
from stockpicker.ledger.store import Ledger
from tests.stockpicker.ledger.scripted import AT, record_script


@pytest.fixture
def scripted(data_dir: Path) -> Ledger:
    return record_script(Ledger(DataDir(data_dir)))


def sp(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


@pytest.mark.usefixtures("scripted")
def test_tick_show_prints_every_event_of_the_tick() -> None:
    # `briefing` is a kind the command has no special handling for.
    assert sp("tick", "show", "r1", "2") == (
        0,
        """\
run r1, tick 2, as of 2026-12-02T21:15:00Z: 4 events

[tick] tick
  next_due: 2026-12-03T21:15:00Z
  skipped: false

[snapshot] snapshot
  as_of: 2026-12-02T21:15:00Z
  prices:
    AAPL: 110
    MSFT: 190

[briefing] briefing
  cash: 79990
  note: |
    hold
    or not

[fill/AAPL] fill
  cost:
    amount: 2.2
    currency: USD
  price: 110
  quantity: -40
  symbol: AAPL
""",
    )


@pytest.mark.usefixtures("scripted")
def test_tick_show_of_the_run_start_and_a_lone_event() -> None:
    status, text = sp("tick", "show", "r2", "1")
    assert status == 0
    assert text.splitlines()[0] == "run r2, tick 1, as of 2026-12-01T21:15:00Z: 1 event"
    status, text = sp("tick", "show", "r1", "0")
    assert status == 0
    assert "  starting_cash:\n    amount: 100000\n    currency: USD\n" in text


@pytest.mark.usefixtures("scripted")
def test_tick_show_errors_are_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert sp("tick", "show", "r1", "9") == (1, "")
    assert capsys.readouterr().err == "sp tick: run r1 has no events at tick 9\n"
    assert sp("tick", "show", "nobody", "1") == (1, "")
    assert capsys.readouterr().err == "sp tick: no run 'nobody' in the ledger\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["tick", "show"],
        ["tick", "show", "r1", "-1"],
        ["tick", "show", "r1", str(2**63)],
        ["tick", "show", "r1", "x"],
    ],
)
def test_tick_usage_errors(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        sp(*argv)
    assert exited.value.code == 2


def test_render_tick_shows_any_json_shape() -> None:
    data = {"empty": {}, "none": [], "items": ["a", {"b": None}, ["c"]], "n": 1.5, "flag": True}
    events = [Event("r1", 3, "custom", "custom", AT[3], data), Event("r1", 3, "bare", "x", AT[3])]
    assert render_tick(events)[2:] == [
        "[custom] custom",
        "  empty: {}",
        "  flag: true",
        "  items:",
        "    - a",
        "    -",
        "      b: null",
        "    -",
        "      - c",
        "  n: 1.5",
        "  none: []",
        "",
        "[bare] x",
        "  (no data)",
    ]
