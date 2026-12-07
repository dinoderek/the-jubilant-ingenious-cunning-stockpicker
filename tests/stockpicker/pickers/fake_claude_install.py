"""Installs the fake `claude` (`tests.stockpicker.pickers.fake_claude`) on `PATH`, and reads
what its calls saw."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.stockpicker.pickers import fake_claude
from tests.stockpicker.pickers.fake_claude import (
    BEHAVIOURS,
    CALLS,
    CLAIM,
    CLAIMS,
    GATHER,
    GRANDCHILD,
    MODEL,
    PLAN,
    RESEARCH,
    RESEARCH_BEHAVIOURS,
    RESEARCH_CALLS,
    REVIEW,
    REVIEW_BEHAVIOURS,
    REVIEW_CALLS,
    STATE,
)

if TYPE_CHECKING:
    import pytest


@dataclass(frozen=True)
class FakeClaude:
    """An installed fake: its state directory, and what its calls saw."""

    state: Path

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / CALLS
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def behaviours(self) -> list[str]:
        return [call["behaviour"] for call in self.calls()]

    def research_calls(self) -> list[dict[str, Any]]:
        path = self.state / RESEARCH_CALLS
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def researched(self) -> list[tuple[str, str]]:
        """Each researcher call's subject and behaviour, sorted (they run in parallel)."""
        return sorted((call["subject"], call["behaviour"]) for call in self.research_calls())

    def review_calls(self) -> list[dict[str, Any]]:
        path = self.state / REVIEW_CALLS
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def reviewed(self) -> list[tuple[str, str]]:
        """Each reviewer call's product and behaviour, sorted (they run in parallel)."""
        return sorted((call["subject"], call["behaviour"]) for call in self.review_calls())

    def claims(self) -> list[str]:
        """The model each cutoff question asked."""
        path = self.state / CLAIMS
        if not path.exists():
            return []
        return [json.loads(line)["model"] for line in path.read_text(encoding="utf-8").splitlines()]

    def grandchild(self) -> int:
        return int((self.state / GRANDCHILD).read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Settings:
    """How every installed fake session behaves: `gather` (module docstring), the model ID
    it reports (`model`; empty for the real CLI's), its answer to the cutoff question,
    and the reviewer sessions' plan (`review`, as the researchers' `research`)."""

    gather: int = 0
    model: str = ""
    claim: str = "2026-06"
    review: str = ""


def install(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: str,
    research: str = "",
    settings: Settings = Settings(),
) -> FakeClaude:
    """Puts a fake `claude` first on `PATH`, playing `plan` (comma-separated behaviours)
    for picker sessions and `research` for researcher sessions, with `settings`, which
    also holds the reviewer sessions' plan."""
    for behaviour in plan.split(","):
        assert behaviour in BEHAVIOURS, behaviour
    for entry in filter(None, research.split(";")):
        for behaviour in entry.split("=", 1)[1].split(","):
            assert behaviour in RESEARCH_BEHAVIOURS, behaviour
    for entry in filter(None, settings.review.split(";")):
        for behaviour in entry.split("=", 1)[1].split(","):
            assert behaviour in REVIEW_BEHAVIOURS, behaviour
    bin_dir, state = root / "fake-bin", root / "fake-state"
    bin_dir.mkdir()
    state.mkdir()
    script = bin_dir / "claude"
    repo = Path(fake_claude.__file__).resolve().parents[3]  # it imports from `tests`
    run = f'exec "{sys.executable}" "{fake_claude.__file__}" "$@"'
    script.write_text(f'#!/bin/sh\nexport PYTHONPATH="{repo}"\n{run}\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(PLAN, plan)
    monkeypatch.setenv(RESEARCH, research)
    monkeypatch.setenv(REVIEW, settings.review)
    monkeypatch.setenv(GATHER, str(settings.gather))
    monkeypatch.setenv(MODEL, settings.model)
    monkeypatch.setenv(CLAIM, settings.claim)
    monkeypatch.setenv(STATE, str(state))
    return FakeClaude(state)
