"""Backend changes select their own research set and package over shared prices."""

from dataclasses import replace
from pathlib import Path

import pytest

from stockpicker.collector.collect import CollectError
from stockpicker.collector.package import find_package
from stockpicker.core.datadir import DataDir
from stockpicker.research.outputs import find_outputs
from stockpicker.research.products import MARKET_FEED, TICKER_FEED, TICKER_PRODUCT
from stockpicker.research.researchset import find_research_set
from tests.stockpicker.collector.test_collect import (
    FRIDAY_OPEN,
    TUESDAY,
    collector,
    market,
    sessions,
    universe,
)
from tests.stockpicker.pickers.fake_claude_install import install
from tests.stockpicker.pickers.fake_codex_install import requests
from tests.stockpicker.research.codex_research import MISSING, codex_agent, fetch, product, setup


def test_a_new_backend_uses_its_own_package_and_reuses_saved_work(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = install(tmp_path, monkeypatch, "ok")
    setup(tmp_path, monkeypatch, {"research: Market feed": [[fetch(MISSING), product(TUESDAY)]]})
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path)
    first = collector(data, definition, source, FRIDAY_OPEN)[0].collect(TUESDAY).package
    agents = definition.research.agents
    updated = replace(
        definition.research, agents={**agents, MARKET_FEED: codex_agent(agents[MARKET_FEED])}
    )
    switched = collector(data, replace(definition, research=updated), source, FRIDAY_OPEN)[0]
    second = switched.collect(TUESDAY).package
    assert second.price_set == first.price_set
    assert second.research_set != first.research_set
    assert second.id != first.id
    [feed] = [
        o.record
        for o in find_outputs(data, "small", TUESDAY)
        if o.record["product"] == MARKET_FEED and o.record["settings"].get("provider") == "codex"
    ]
    assert feed["evidence"] == []
    research, review = feed["sessions"]
    assert (research["provider"], research["fetches"], review["fetches"]) == ("codex", 1, 5)
    assert all(v["checked"] == "fetch" and v["source"] == "confirmed" for v in feed["verdicts"])
    before = requests(tmp_path), sessions(claude)
    assert switched.collect(TUESDAY).package == second
    assert (requests(tmp_path), sessions(claude)) == before


def test_quota_preserves_completed_outputs_and_resumes_the_same_package(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = install(tmp_path, monkeypatch, "ok")
    setup(
        tmp_path,
        monkeypatch,
        {
            "research: AAPL ticker feed": ["limit", [product(TUESDAY, TICKER_PRODUCT, "AAPL")]],
            "research: MSFT ticker feed": [[product(TUESDAY, TICKER_PRODUCT, "MSFT")]],
        },
    )
    data, definition = DataDir(data_dir), universe(tmp_path)
    agents = definition.research.agents
    settings = replace(
        definition.research,
        concurrency=1,
        agents={**agents, TICKER_FEED: codex_agent(agents[TICKER_FEED])},
    )
    collect = collector(data, replace(definition, research=settings), market(), FRIDAY_OPEN)[0]

    with pytest.raises(CollectError, match="research hit a session usage limit"):
        collect.collect(TUESDAY)
    [filed] = find_outputs(data, "small", TUESDAY)
    assert filed.record["product"] == MARKET_FEED
    assert find_research_set(data, "small", TUESDAY, settings.digest()) is None
    assert find_package(data, "small", TUESDAY, settings.digest()) is None

    assert collect.collect(TUESDAY).package.research_set
    assert len(find_outputs(data, "small", TUESDAY)) == 5
    assert claude.researched().count(("Market feed", "product")) == 1
