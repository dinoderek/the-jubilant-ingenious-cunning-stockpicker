"""Backend changes select their own research set and package over shared prices."""

from dataclasses import replace
from pathlib import Path

import pytest

from stockpicker.collector.collect import CollectError
from stockpicker.core.datadir import DataDir
from stockpicker.core.timeutil import parse_instant
from stockpicker.research.outputs import OutputKey, file_output, find_outputs
from stockpicker.research.products import MARKET, MARKET_FEED
from tests.stockpicker.collector.test_collect import (
    FRIDAY_OPEN,
    TUESDAY,
    collector,
    market,
    sessions,
    universe,
)
from tests.stockpicker.pickers.fake_claude_install import install


def test_a_new_backend_uses_its_own_package_and_reuses_saved_work(
    tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = install(tmp_path, monkeypatch, "ok")
    data, source = DataDir(data_dir), market()
    definition = universe(tmp_path)
    first = collector(data, definition, source, FRIDAY_OPEN)[0].collect(TUESDAY).package
    before = sessions(claude)
    agents = definition.research.agents
    changed = replace(agents[MARKET_FEED], backend="codex")
    updated = replace(definition.research, agents={**agents, MARKET_FEED: changed})
    switched = collector(data, replace(definition, research=updated), source, FRIDAY_OPEN)[0]
    with pytest.raises(CollectError, match=r"research\.market_feed: backend 'codex' cannot launch"):
        switched.collect(TUESDAY)
    assert sessions(claude) == before

    [feed] = [
        o.record for o in find_outputs(data, "small", TUESDAY) if o.record["product"] == MARKET_FEED
    ]
    settings = {**feed["settings"], "provider": "codex"}
    key = OutputKey("small", TUESDAY, parse_instant(feed["since"]), MARKET_FEED, MARKET, settings)
    file_output(data, key, {**feed, "settings": settings})
    second = switched.collect(TUESDAY).package
    assert second.price_set == first.price_set
    assert second.research_set != first.research_set
    assert second.id != first.id
    assert switched.collect(TUESDAY).package == second
    assert sessions(claude) == before
