"""The picker interface: given a briefing, return target-weight orders and notes.

Every picker kind, the Claude CLI picker and the baselines alike, implements
`Picker`. A kind is built once per run per `sp tick` from a `PickerSetup`, and
asked once per tick. It sees the tick's briefing, the tick's price snapshot
(the only prices its orders fill at) and the notes it left at its last tick.
A picker that cannot decide raises `PickerError`: the run then holds its
positions for that tick, and the error is recorded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from stockpicker.core.config import ExperimentConfig, RunSpec
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import PriceSnapshot, TargetWeightOrder
from stockpicker.pickers.briefing import Briefing


class PickerError(Exception):
    """A picker could not decide this tick; the run holds its positions."""


@dataclass(frozen=True)
class Decision:
    """A picker's answer: target weights with a reason each, and notes for its next tick."""

    orders: tuple[TargetWeightOrder, ...]
    notes: str


@dataclass(frozen=True)
class PickerSetup:
    """What a picker kind is built from: its run, the experiment, the run's spec (whose
    `table()` holds the kind's own settings) and the data directory."""

    run: str
    config: ExperimentConfig
    spec: RunSpec
    data: DataDir


class Picker(Protocol):
    """Decides a run's target weights at one tick."""

    def decide(self, briefing: Briefing, prices: PriceSnapshot, notes: str) -> Decision:
        """The run's orders and new notes; raises PickerError if it cannot decide."""
        ...
