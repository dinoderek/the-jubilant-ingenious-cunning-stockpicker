"""The `claude` picker kind: a lean headless Claude CLI session decides each tick.

A decision runs up to two phases, each in a fresh workspace
(`stockpicker.pickers.workspace`) holding fresh copies, with the experiment's
`[picker]` model, effort and timeout (`stockpicker.pickers.session`):

1. `decide`: a session writes `orders.json` and `notes.md`. The orders are
   validated: their shape (`stockpicker.pickers.orders`), then a dry run of the
   broker against the briefing's portfolio, so an order the broker would refuse
   is caught too. Valid orders are the decision.
2. `repair`, only if they were invalid: one fresh session, given the problems
   and the invalid file. Orders of the right shape are then the decision, and
   the broker refuses, with a reason, any order it still cannot fill; a file of
   the wrong shape, or none, holds the run this tick.

In either phase a session that crashes or times out is tried again, up to the
`[picker]` retries; a phase with no finished session holds the run. The usage
limit holds the run at once, with no retry. The notes of the last finished
session are the decision's notes; a hold keeps the earlier ones.

Each session's transcript is filed in `sessions/` (`stockpicker.ledger.transcripts`),
and the decision's `session` data, recorded as the tick's `session` event, is:

    outcome      orders, invalid (held), failed (held) or usage-limit (held)
    attempts     how many sessions ran
    duration_ms  their total wall-clock time
    tokens       their total tokens: input, output, cache_creation, cache_read
    problems     the problems the repair was given, or empty
    sessions     each session: purpose (decide or repair), outcome (ok, crash,
                 timeout or usage-limit), exit, duration_ms, tokens, transcript
                 (the pointer to its transcript)
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from stockpicker.broker import execute as broker
from stockpicker.broker.rules import Rules, rules_for
from stockpicker.core.types import Money, PortfolioState, PriceSnapshot, TargetWeightOrder
from stockpicker.data.store import MarketStore
from stockpicker.ledger.transcripts import record_transcript
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.interface import Decision, PickerError, PickerSetup, Research
from stockpicker.pickers.orders import OrdersError, parse_orders
from stockpicker.pickers.registry import register
from stockpicker.pickers.session import (
    Clock,
    Outcome,
    SessionResult,
    Tokens,
    command,
    run_session,
)
from stockpicker.pickers.workspace import ORDERS, Repair, WorkspaceInputs, build_workspace
from stockpicker.pickers.workspace import read_output as read_workspace

DECIDE = "decide"
REPAIR = "repair"
DECIDED = "orders"
INVALID = "invalid"
FAILED = "failed"
USAGE_LIMIT = "usage-limit"
MISSING = f"{ORDERS} is missing"


@register("claude")
class ClaudePicker:
    """Asks a headless Claude CLI session for each tick's orders."""

    def __init__(self, setup: PickerSetup, clock: Clock = time.monotonic):
        setup.spec.table().done()
        config = setup.config
        self._setup = setup
        self._argv = command(config.picker.model, config.picker.effort)
        self._rules = rules_for(config.universe.symbols, config.portfolio)
        self._store = MarketStore(setup.data)
        self._clock = clock

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """The orders a session writes, repaired once if invalid (module docstring)."""
        log = _Log(self._setup, briefing, self._argv)
        prompt = self._setup.config.prompt
        inputs = WorkspaceInputs(prompt, briefing, prices, notes, self._store, research)
        text, notes = self._phase(log, DECIDE, inputs)
        orders, problems = validate(text, briefing, prices, self._rules)
        if not problems:
            return Decision(orders, notes, log.data(DECIDED))
        log.problems = problems
        repair = Repair(text, problems)
        text, notes = self._phase(log, REPAIR, replace(inputs, notes=notes, repair=repair))
        orders, problems = check_shape(text)
        if problems:
            raise PickerError(
                f"{ORDERS} still invalid after a repair: {'; '.join(problems)}",
                log.data(INVALID),
            )
        return Decision(orders, notes, log.data(DECIDED))

    def _phase(self, log: _Log, purpose: str, inputs: WorkspaceInputs) -> tuple[str | None, str]:
        """The output of the phase's first finished session, trying again after a crash or
        a timeout; raises PickerError for the usage limit, or when every attempt failed."""
        attempts = 1 + self._setup.config.picker.retries
        for _ in range(attempts):
            with tempfile.TemporaryDirectory(prefix="stockpicker-workspace-") as scratch:
                workspace = Path(scratch)
                build_workspace(workspace, inputs)
                timeout = self._setup.config.picker.timeout
                result = run_session(self._argv, workspace, timeout, self._clock)
                log.add(purpose, result)
                if result.outcome is Outcome.USAGE_LIMIT:
                    raise PickerError(
                        "the Claude usage limit is reached; held without a retry",
                        log.data(USAGE_LIMIT),
                    )
                if result.outcome is Outcome.OK:
                    return read_workspace(workspace)
        raise PickerError(f"no {purpose} session finished in {attempts} attempts", log.data(FAILED))


def check_shape(text: str | None) -> tuple[tuple[TargetWeightOrder, ...], tuple[str, ...]]:
    """The orders an `orders.json` text holds, or the problems with its shape."""
    if text is None:
        return (), (MISSING,)
    try:
        return parse_orders(text), ()
    except OrdersError as error:
        return (), error.problems


def validate(
    text: str | None, briefing: Briefing, prices: PriceSnapshot, rules: Rules
) -> tuple[tuple[TargetWeightOrder, ...], tuple[str, ...]]:
    """The orders, and every problem with them: their shape, or else each order the broker
    would refuse at these prices for the briefing's portfolio."""
    orders, problems = check_shape(text)
    if problems:
        return orders, problems
    portfolio = PortfolioState(
        Money(briefing.cash, briefing.currency),
        {p.symbol: p.quantity for p in briefing.positions},
    )
    execution = broker.execute(portfolio, prices, orders, rules)
    refused = tuple(f"{r.target.symbol}: {r.detail}" for r in execution.rejections)
    return orders, refused


class _Log:
    """The sessions of one decision: their transcripts filed, their summaries kept."""

    def __init__(self, setup: PickerSetup, briefing: Briefing, argv: list[str]):
        self._setup = setup
        self._briefing = briefing
        self._argv = argv
        self._sessions: list[dict[str, Any]] = []
        self._tokens = Tokens()
        self._duration_ms = 0
        self.problems: tuple[str, ...] = ()

    def add(self, purpose: str, result: SessionResult) -> None:
        summary = {
            "purpose": purpose,
            "outcome": result.outcome.value,
            "exit": result.exit,
            "duration_ms": result.duration_ms,
            "tokens": result.tokens.to_data(),
        }
        record = {
            "run": self._setup.run,
            "tick": self._briefing.tick,
            "session": len(self._sessions) + 1,
            "argv": self._argv,
            **summary,
            "events": result.events,
            "stderr": result.stderr,
        }
        pointer = record_transcript(self._setup.data, self._briefing.now, record)
        self._sessions.append({**summary, "transcript": pointer})
        self._tokens += result.tokens
        self._duration_ms += result.duration_ms

    def data(self, outcome: str) -> dict[str, Any]:
        return {
            "outcome": outcome,
            "attempts": len(self._sessions),
            "duration_ms": self._duration_ms,
            "tokens": self._tokens.to_data(),
            "problems": list(self.problems),
            "sessions": list(self._sessions),
        }
