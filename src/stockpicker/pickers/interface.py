"""The picker interface: given a briefing, return target-weight orders and notes.

Every picker kind, the Claude CLI picker and the baselines alike, implements
`Picker`. A kind is built once per run per `sp tick` from a `PickerSetup`, and
asked once per tick. It sees the tick's briefing, the tick's price snapshot
(the only prices its orders fill at), the notes it left at its last tick, and
the research the harness fixed for the tick (`stockpicker.research`), which a
kind may ignore.
A picker that cannot decide raises `PickerError`: the run then holds its
positions for that tick, and the error is recorded. A picker that runs model
sessions reports what they did as `session` data, on its decision or its
error, and the ledger records it as the tick's `session` event.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from stockpicker.core.config import ExperimentConfig, RunSpec
from stockpicker.core.datadir import DataDir
from stockpicker.core.types import PriceSnapshot, TargetWeightOrder
from stockpicker.pickers.briefing import Briefing


class PickerError(Exception):
    """A picker could not decide this tick; the run holds its positions.

    `session` is what the picker's model sessions did, if it ran any."""

    def __init__(self, message: str = "", session: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.session = session


@dataclass(frozen=True)
class Decision:
    """A picker's answer: target weights with a reason each, notes for its next tick, and
    what its model sessions did, if it ran any."""

    orders: tuple[TargetWeightOrder, ...]
    notes: str
    session: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Research:
    """The files served at a tick beside the briefing and notes: each file of a workspace's
    `research/` directory, by file name, with its text, and, when the tick's inputs come
    from a package, each file of its `prices/` directory the same way. `prices` is None
    when the harness writes `prices/` itself, from the tick's snapshot."""

    files: Mapping[str, str] = field(default_factory=dict)
    prices: Mapping[str, str] | None = None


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

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """The run's orders and new notes; raises PickerError if it cannot decide."""
        ...
