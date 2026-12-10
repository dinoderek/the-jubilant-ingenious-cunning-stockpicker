"""Research job keys for independent researcher and reviewer backend selection."""

from dataclasses import replace
from pathlib import Path

import pytest

from stockpicker.core.datadir import DataDir
from stockpicker.pickers.cutoff import CutoffGuard
from stockpicker.research.citations import Source
from stockpicker.research.collect import _job, _Run, _verified
from stockpicker.research.outputs import FAILED, file_output, find_output
from stockpicker.research.products import MARKET, MARKET_PRODUCT, TICKER_PRODUCT
from tests.stockpicker.research.test_collect import AAPL, CUTOFF, NEXT, SOURCE, tick


@pytest.mark.parametrize("role", ["market_feed", "ticker_feed", "reviewer"])
def test_only_jobs_using_the_changed_backend_miss_their_output_lookup(
    tmp_path: Path, role: str
) -> None:
    data = DataDir(tmp_path)
    old = tick()
    agents = {**old.settings.agents, role: replace(old.settings.agents[role], backend="codex")}
    updated = replace(old, settings=replace(old.settings, agents=agents))
    for product, subject in ((MARKET_PRODUCT, MARKET), (TICKER_PRODUCT, AAPL)):
        stored = file_output(
            data, _job(old, product, subject).key, {"outcome": FAILED, "sections": []}
        )
        key = _job(updated, product, subject).key
        if role == "reviewer":
            assert key.settings["reviewer"]["provider"] == "codex"
            assert find_output(data, key) is None
        elif role == product.name:
            assert key.settings["provider"] == "codex"
            assert find_output(data, key) is None
        else:
            assert find_output(data, key) == stored


def test_collection_looks_up_confirmations_for_the_configured_reviewer_backend(
    tmp_path: Path,
) -> None:
    data = DataDir(tmp_path)
    first, later = tick(), tick(NEXT)
    key = _job(first, TICKER_PRODUCT, AAPL).key
    verdict = {**SOURCE, "source": "confirmed", "checked": "fetch"}
    file_output(data, key, {"sections": [], "verdicts": [verdict]})

    run = _Run(data, later, CutoffGuard(data, later.cutoff), lambda: 0.0)
    source = Source(**SOURCE)
    assert _verified(run, ()).verified.of(source) == CUTOFF
    agents = later.settings.agents
    changed = {**agents, "reviewer": replace(agents["reviewer"], backend="codex")}
    switched = replace(run, tick=replace(later, settings=replace(later.settings, agents=changed)))
    assert _verified(switched, ()).verified.of(source) is None
