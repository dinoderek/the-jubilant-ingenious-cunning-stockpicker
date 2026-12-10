"""The `claude` and `codex` picker kinds: a headless session decides each tick.

A decision runs up to two phases, each in a fresh workspace
(`stockpicker.pickers.workspace`) holding fresh copies of the package's files, with
its picker configuration's model, effort and timeout (`stockpicker.pickers.session`):

1. `decide`: a session writes `orders.json` and `notes.md`. The orders are
   validated: their shape (`stockpicker.pickers.orders`), then a dry run of the
   broker against the briefing's portfolio at the package's last closes, as the
   picker sees them, since the opening prices it will fill at are hidden from it,
   so an order the broker would refuse is caught too. Valid orders are the decision.
2. `repair`, only if they were invalid: one fresh session, given the problems
   and the invalid file. Orders of the right shape are then the decision, and
   the broker refuses, with a reason, any order it still cannot fill; a file of
   the wrong shape, or none, holds the run this tick.

Crashes and timeouts can retry up to the configured count. Codex gets one
repair launch. A phase with no finished session holds the run. A usage limit,
a Codex turn or tool limit, or a cutoff refusal holds the run immediately.
The cutoff guard (`stockpicker.pickers.cutoff`) uses the briefing's `now`.
The notes of the last finished session are the decision's notes; a hold keeps
the run's earlier notes. The tradable symbols are the briefing's.

Each session's transcript is filed in `sessions/` (`stockpicker.ledger.filed`),
and the decision's `session` data, recorded as the tick's `session` event, is:

    outcome      orders, invalid (held), failed (held), usage-limit (held) or
                 refused (held)
    attempts     how many sessions ran
    duration_ms  their total wall-clock time
    tokens       their observed token totals: input, output, cache_creation, cache_read
    problems     the problems the repair was given, or empty
    sessions     each session: purpose (decide or repair), model (the exact ID it
                 reported, or null), outcome (ok, refused, crash, timeout,
                 turn-limit or usage-limit), exit, duration_ms, tokens, transcript (the pointer
                 to its transcript, which also holds the guard's `refusal`).
                 Codex also records requested_model, requested_effort and reported_effort.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from stockpicker.broker import execute as broker
from stockpicker.broker.rules import Rules, rules_for
from stockpicker.core.config import CLAUDE, CODEX
from stockpicker.core.types import Money, PortfolioState, PriceSnapshot, TargetWeightOrder
from stockpicker.ledger.filed import record_transcript
from stockpicker.pickers.briefing import Briefing
from stockpicker.pickers.codex import CodexRequest, run_codex
from stockpicker.pickers.codex_tools import Role
from stockpicker.pickers.cutoff import CutoffGuard, load_table
from stockpicker.pickers.interface import Decision, PickerError, PickerSetup, Research
from stockpicker.pickers.orders import OrdersError, parse_orders
from stockpicker.pickers.registry import register
from stockpicker.pickers.session import (
    Clock,
    Outcome,
    SessionResult,
    command,
    run_session,
)
from stockpicker.pickers.workspace import (
    CODEX_PROTOCOL,
    ORDERS,
    Repair,
    WorkspaceInputs,
    build_workspace,
    task_instructions,
)
from stockpicker.pickers.workspace import read_output as read_workspace

DECIDE = "decide"
REPAIR = "repair"
DECIDED = "orders"
INVALID = "invalid"
FAILED = "failed"
USAGE_LIMIT = "usage-limit"
REFUSED = "refused"
MISSING = f"{ORDERS} is missing"


@register(CLAUDE)
@register(CODEX)
class ModelPicker:
    """Asks a file-only model session for each tick's orders."""

    def __init__(self, setup: PickerSetup, clock: Clock = time.monotonic):
        setup.picker.table().done()
        self._backend = setup.picker.kind
        agent = setup.picker.agent
        if agent is None:
            raise setup.picker.table().fail(
                "kind", f"a {self._backend} picker needs a model and effort"
            )
        self._setup = setup
        self._agent = agent
        self._argv = command(agent.model, agent.effort) if self._backend == CLAUDE else None
        self._table = load_table()
        self._clock = clock

    def decide(
        self, briefing: Briefing, prices: PriceSnapshot, notes: str, research: Research
    ) -> Decision:
        """The orders a session writes, repaired once if invalid (module docstring)."""
        log = _Log(self._setup, briefing, self._argv)
        prompt = self._setup.picker.prompt
        inputs = WorkspaceInputs(prompt, briefing, notes, research)
        text, notes = self._phase(log, DECIDE, inputs)
        rules = rules_for(briefing.constraints.universe, self._setup.portfolio)
        orders, problems = validate(text, briefing, prices, rules)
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
        a timeout; raises PickerError for the usage limit or a refusal, or when every
        attempt failed."""
        attempts = 1 if self._backend == CODEX and purpose == REPAIR else 1 + self._agent.retries
        guard = CutoffGuard(self._setup.data, inputs.briefing.now, self._table)
        for _ in range(attempts):
            with tempfile.TemporaryDirectory(prefix="stockpicker-workspace-") as scratch:
                workspace = Path(scratch)
                build_workspace(workspace, inputs, claude=self._backend == CLAUDE)
                result = self._run(workspace, inputs, guard)
                log.add(purpose, result)
                if result.outcome is Outcome.REFUSED:
                    raise PickerError(
                        f"refused by the cutoff guard, held without a retry: {result.refusal}",
                        log.data(REFUSED),
                    )
                if result.outcome is Outcome.USAGE_LIMIT:
                    provider = self._backend.capitalize()
                    raise PickerError(
                        f"the {provider} usage limit is reached; held without a retry",
                        log.data(USAGE_LIMIT),
                    )
                if self._backend == CODEX and result.outcome is Outcome.TURN_LIMIT:
                    raise PickerError(
                        "the Codex turn or tool limit is reached; held without a retry",
                        log.data(FAILED),
                    )
                if result.outcome is Outcome.OK:
                    staged = result.files if self._backend == CODEX else None
                    return read_workspace(workspace, staged)
        raise PickerError(f"no {purpose} session finished in {attempts} attempts", log.data(FAILED))

    def _run(self, workspace: Path, inputs: WorkspaceInputs, guard: CutoffGuard) -> SessionResult:
        agent = self._agent
        if self._argv is not None:
            return run_session(self._argv, workspace, agent.timeout, guard, self._clock)
        prompt = task_instructions(inputs.prompt, inputs.repair)
        request = CodexRequest(agent.model, agent.effort, Role.PICKER, CODEX_PROTOCOL, prompt)
        return run_codex(request, workspace, agent.timeout, guard.codex)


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

    def __init__(self, setup: PickerSetup, briefing: Briefing, argv: list[str] | None):
        self._setup = setup
        self._briefing = briefing
        self._argv = argv
        self._sessions: list[dict[str, Any]] = []
        self._tokens: dict[str, int | None] = {}
        self._duration_ms = 0
        self.problems: tuple[str, ...] = ()

    def add(self, purpose: str, result: SessionResult) -> None:
        counts = result.tokens.to_data()
        summary = {
            "purpose": purpose,
            "model": result.model,
            "outcome": result.outcome.value,
            "exit": result.exit,
            "duration_ms": result.duration_ms,
            "tokens": counts,
        }
        if self._setup.picker.kind == CODEX:
            summary.update(
                requested_model=result.requested_model,
                requested_effort=result.requested_effort,
                reported_effort=result.reported_effort,
            )
        record: dict[str, Any] = {
            "run": self._setup.run,
            "tick": self._briefing.tick,
            "session": len(self._sessions) + 1,
            **summary,
            "refusal": result.refusal,
            "events": result.events,
            "stderr": result.stderr,
        }
        if self._argv is not None:
            record["argv"] = self._argv
        pointer = record_transcript(self._setup.data, self._briefing.now, record)
        self._sessions.append({**summary, "transcript": pointer})
        for name, count in counts.items():
            observed = self._tokens.setdefault(name, None)
            if count is not None:
                self._tokens[name] = (observed or 0) + count
        self._duration_ms += result.duration_ms

    def data(self, outcome: str) -> dict[str, Any]:
        return {
            "outcome": outcome,
            "attempts": len(self._sessions),
            "duration_ms": self._duration_ms,
            "tokens": self._tokens,
            "problems": list(self.problems),
            "sessions": list(self._sessions),
        }
