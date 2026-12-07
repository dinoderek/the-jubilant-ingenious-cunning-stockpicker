"""A picker's inputs from a package: the same bytes for every run, and no fill price."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.broker.execute import RejectReason, Side, execute_at_open
from stockpicker.broker.rules import rules_for
from stockpicker.collector.inputs import CONTENTS, PackageInputs, load_inputs
from stockpicker.collector.package import Package, PackageError, file_package
from stockpicker.core.config import Portfolio, load_experiment
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import Money, PortfolioState, Symbol
from stockpicker.data.priceset import save_price_set
from stockpicker.data.served import keyed
from stockpicker.data.store import MarketStore
from stockpicker.ledger.filed import FILLS, file_once
from stockpicker.pickers.workspace import PACKAGE_PROTOCOL, WorkspaceInputs, build_workspace
from stockpicker.research.outputs import FAILED
from stockpicker.research.products import COMPANY_FILE
from stockpicker.research.researchset import build_research_set
from stockpicker.runner.briefing import RunSituation, package_briefing
from stockpicker.universe.builder import ResolvedUniverse
from tests.stockpicker.data.fakes import bar, history
from tests.stockpicker.pickers.test_baselines import REPO, picker
from tests.stockpicker.research.test_researchset import (
    CUTOFF,
    DAY,
    SETTINGS,
    Store,
    earlier,
    tick_of,
)

AAPL, MSFT, KO, GS = Symbol("AAPL"), Symbol("MSFT"), Symbol("KO"), Symbol("GS")
SESSIONS = [CUTOFF - DAY * n + timedelta(hours=7, minutes=30) for n in (5, 4, 3, 2, 1)]
OPENS = {AAPL: "987.654321", MSFT: "876.543219", GS: "765.432198"}
SESSION_OPEN = CUTOFF + timedelta(hours=1)
PORTFOLIO: Portfolio = load_experiment(REPO / "experiments" / "mvp").portfolio


def made(data: DataDir) -> Package:
    """A package of AAPL and MSFT (served), KO (a member with no company file, so withheld)
    and GS (held, no longer a member), with a fill-price record beside it. Its research
    set covers three earlier ticks, the oldest with no feeds filed."""
    resolved = ResolvedUniverse(
        "universes/x:1", "small", CUTOFF, "small-00000000", (AAPL, MSFT, KO)
    )
    market = MarketStore(data.ensure())
    bars = {
        symbol: history(*(bar(at, f"{base + n}.25") for n, at in enumerate(SESSIONS)))
        for symbol, base in ((AAPL, 100), (MSFT, 200), (KO, 50), (GS, 300))
    }
    market.write(bars, CUTOFF - timedelta(hours=1), "fake")
    prices = save_price_set(market, resolved, [AAPL, MSFT, KO, GS], past=True)
    for at in (CUTOFF, *earlier(2)):
        tick_of(data, at)
    for symbol in (AAPL, MSFT):
        Store(data).put(CUTOFF - DAY * 3, COMPANY_FILE, symbol)
    Store(data).put(CUTOFF, COMPANY_FILE, KO, fail=(FAILED, "no file for KO"))
    research = build_research_set(data, resolved, SETTINGS, earlier(3))
    record = {
        "schema": 1,
        "universe": "small",
        "instant": "2026-12-08T13:30:00Z",
        "session_open": "2026-12-08T14:30:00Z",
        "source": "fake",
        "opens": OPENS,
        "missing": [],
    }
    file_once(data, FILLS, CUTOFF, record, keyed("small", CUTOFF))
    return file_package(data, resolved, prices, research)


def run(name: str, **held: str) -> RunSituation:
    positions = {Symbol(s): Decimal(q) for s, q in held.items()}
    return RunSituation(
        run=name,
        tick=3,
        next_tick=CUTOFF + DAY,
        portfolio=PortfolioState(Money(Decimal("50000")), positions),
        starting_value=Decimal("100000"),
        earlier_values=(Decimal("99000"), Decimal("101000")),
    )


def files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def workspace(tmp_path: Path, inputs: PackageInputs, situation: RunSituation, notes: str) -> Path:
    directory = tmp_path / situation.run
    directory.mkdir()
    given = package_briefing(inputs, situation, PORTFOLIO)
    unused = MarketStore(DataDir(tmp_path / "unused"))
    build_workspace(
        directory,
        WorkspaceInputs("Pick well.\n", given, inputs.prices, notes, unused, inputs.research),
    )
    return directory


@pytest.fixture
def inputs(data_dir: Path) -> PackageInputs:
    return load_inputs(DataDir(data_dir), made(DataDir(data_dir)))


def test_two_runs_at_one_package_get_byte_identical_price_and_research_files(
    tmp_path: Path, data_dir: Path, inputs: PackageInputs
) -> None:
    one = workspace(tmp_path, inputs, run("one"), "likes AAPL\n")
    two = workspace(tmp_path, inputs, run("two", AAPL="10", GS="2"), "likes cash\n")
    for part in ("prices", "research"):
        assert files(one / part) == files(two / part)
        assert files(one / part)
    assert files(one) != files(two)
    assert load_inputs(DataDir(data_dir), inputs.package) == inputs


def test_no_fill_price_appears_anywhere_in_a_workspace(
    tmp_path: Path, inputs: PackageInputs
) -> None:
    directory = workspace(tmp_path, inputs, run("held", AAPL="10", GS="2"), "")
    everything = b"\n".join(files(directory).values()).decode()
    for price in OPENS.values():
        assert price not in everything
        assert price[:6] not in everything


def test_a_withheld_symbol_is_absent_from_prices_research_and_the_briefing(
    tmp_path: Path, inputs: PackageInputs
) -> None:
    found = files(workspace(tmp_path, inputs, run("r"), ""))
    assert not [name for name in found if "KO" in name]
    text = b"\n".join(content for name, content in found.items() if name != "CLAUDE.md").decode()
    assert not re.search(r"\bKO\b", text)
    assert inputs.symbols == (AAPL, GS, MSFT)
    assert set(inputs.prices.prices) == {AAPL, GS, MSFT}
    assert b'"universe": [\n      "AAPL",\n      "MSFT"\n    ]' in found["briefing.json"]


def test_the_price_files_come_from_the_price_set_and_are_headed_by_last_close(
    inputs: PackageInputs,
) -> None:
    served = inputs.research.prices
    assert served is not None
    assert sorted(served) == ["AAPL.csv", "GS.csv", "MSFT.csv", "summary.csv"]
    summary = served["summary.csv"].splitlines()
    assert summary[0].startswith("symbol,last_close,price_time,bars,")
    assert [row.split(",")[0] for row in summary[1:]] == ["AAPL", "GS", "MSFT"]
    assert summary[1].startswith("AAPL,104.25,2026-12-07T21:00:00Z,5,")
    assert served["AAPL.csv"].splitlines()[0] == "time,open,high,low,close,volume"
    assert len(served["AAPL.csv"].splitlines()) == 6
    assert inputs.prices.as_of == CUTOFF
    assert inputs.prices.prices[GS] == Decimal("304.25")


def test_the_research_files_are_headed_by_their_instants_and_indexed_with_ages(
    inputs: PackageInputs,
) -> None:
    served = inputs.research.files
    stamps = ("20261208T133000Z", "20261207T133000Z", "20261206T133000Z")
    assert sorted(served) == sorted(
        [
            CONTENTS,
            "AAPL.md",
            "MSFT.md",
            *(f"market-{s}.md" for s in stamps),
            *(f"{symbol}-feed-{s}.md" for symbol in ("AAPL", "MSFT") for s in stamps),
        ]
    )
    assert "Assembled for 2026-12-07T13:30:00Z." in served["market-20261207T133000Z.md"]
    assert "Assembled for 2026-12-05T13:30:00Z." in served["AAPL.md"]
    index = served[CONTENTS]
    assert index.startswith("# Research for the tick at 2026-12-08T13:30:00Z\n")
    assert "| `market-20261207T133000Z.md` | market feed | 2026-12-07T13:30:00Z | 1d |" in index
    assert "| `AAPL.md` | AAPL company file | 2026-12-05T13:30:00Z | 3d |" in index
    assert (
        "| `MSFT-feed-20261208T133000Z.md` | MSFT ticker feed | 2026-12-08T13:30:00Z | 0s |"
        in index
    )


def test_a_gap_is_listed_without_its_reason_and_a_withheld_symbols_gap_is_not(
    data_dir: Path,
) -> None:
    data = DataDir(data_dir)
    package = made(data)
    index = load_inputs(data, package).research.files[CONTENTS]
    assert index.endswith(
        "\n## Gaps\n\nNothing could be served for these:\n\n"
        "- market_feed for market, assembled for 2026-12-05T13:30:00Z: missing\n"
        "- ticker_feed for AAPL, assembled for 2026-12-05T13:30:00Z: missing\n"
        "- ticker_feed for MSFT, assembled for 2026-12-05T13:30:00Z: missing\n"
    )
    research = build_research_set(
        data,
        ResolvedUniverse("universes/x:1", "small", CUTOFF, "small-00000000", (AAPL, MSFT, KO)),
        SETTINGS,
        earlier(3),
    )
    assert any(g.subject == "KO" and g.reason == "no file for KO" for g in research.gaps)
    assert "KO" not in index
    assert "no file for KO" not in index


def test_a_package_whose_records_are_gone_or_changed_is_refused(data_dir: Path) -> None:
    data = DataDir(data_dir)
    package = made(data)
    with pytest.raises(PackageError, match="price set"):
        load_inputs(data, replace(package, price_set="small-ffffffff"))
    with pytest.raises(PackageError, match="research set"):
        load_inputs(data, replace(package, research_set="small-ffffffff"))
    with pytest.raises(PackageError, match="price set"):
        load_inputs(data, replace(package, instant=datetime(2026, 12, 9, 13, 30, tzinfo=UTC)))


@pytest.mark.parametrize(
    ("kind", "held", "settings"),
    [
        ("equal-weight", {"GS": "2"}, {}),
        ("random", {"GS": "2"}, {"seed": 7}),
        ("buy-and-hold-index", {}, {}),
    ],
)
def test_each_baseline_decides_from_the_package_inputs_and_fills_at_the_opens(
    tmp_path: Path, inputs: PackageInputs, kind: str, held: dict[str, str], settings: dict[str, int]
) -> None:
    situation = run("b", **held)
    given = package_briefing(inputs, situation, PORTFOLIO)
    decision = picker(kind, tmp_path, **settings).decide(given, inputs.prices, "", inputs.research)
    assert decision.orders
    assert {o.symbol for o in decision.orders} <= {AAPL, MSFT, GS}
    opens = {Symbol(s): Decimal(p) for s, p in OPENS.items()}
    rules = rules_for(given.constraints.universe, PORTFOLIO)
    executed = execute_at_open(situation.portfolio, opens, SESSION_OPEN, decision.orders, rules)
    assert executed.rejections == ()
    assert executed.fills
    assert all(fill.price == opens[fill.order.symbol] for fill in executed.fills)


def test_a_baseline_trades_only_what_the_package_serves_to_the_run(
    tmp_path: Path, inputs: PackageInputs
) -> None:
    fresh = package_briefing(inputs, run("b"), PORTFOLIO)
    index = picker("buy-and-hold-index", tmp_path).decide(fresh, inputs.prices, "", inputs.research)
    assert {o.symbol for o in index.orders} == {AAPL, MSFT}
    equal = picker("equal-weight", tmp_path).decide(fresh, inputs.prices, "", inputs.research)
    assert {o.symbol for o in equal.orders} == {AAPL, MSFT}
    holding_gs = package_briefing(inputs, run("b", GS="2"), PORTFOLIO)
    equal = picker("equal-weight", tmp_path).decide(holding_gs, inputs.prices, "", inputs.research)
    assert {o.symbol for o in equal.orders} == {AAPL, GS, MSFT}


def test_an_order_for_a_symbol_with_no_open_is_rejected_while_the_others_fill(
    tmp_path: Path, inputs: PackageInputs
) -> None:
    situation = run("b")
    given = package_briefing(inputs, situation, PORTFOLIO)
    decision = picker("equal-weight", tmp_path).decide(given, inputs.prices, "", inputs.research)
    rules = rules_for(given.constraints.universe, PORTFOLIO)
    executed = execute_at_open(
        situation.portfolio, {AAPL: Decimal("987.654321")}, SESSION_OPEN, decision.orders, rules
    )
    assert [(r.target.symbol, r.reason) for r in executed.rejections] == [
        (MSFT, RejectReason.NO_OPENING_PRICE)
    ]
    assert [(f.order.symbol, f.order.side) for f in executed.fills] == [(AAPL, Side.BUY)]


def test_the_packaged_protocol_says_orders_fill_at_the_next_open(
    tmp_path: Path, inputs: PackageInputs
) -> None:
    text = (workspace(tmp_path, inputs, run("r"), "") / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.startswith(PACKAGE_PROTOCOL)
    assert "fill at the next market open" in text
    assert "fill at once" not in text
