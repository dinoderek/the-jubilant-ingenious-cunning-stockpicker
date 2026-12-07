"""The `world` fixture: a `Harness` on the simulated experiment and universe, as each
acceptance test sets it up."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.stockpicker.cli.run_harness import Harness, Setup

World = Callable[..., Harness]


@pytest.fixture
def world(
    tmp_path: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> World:
    """Builds the test's one harness from a `Setup`."""

    def build(setup: Setup | None = None) -> Harness:
        return Harness(tmp_path, data_dir, monkeypatch, capsys, setup)

    return build
