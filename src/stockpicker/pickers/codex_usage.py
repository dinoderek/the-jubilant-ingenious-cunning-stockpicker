"""Reconcile Codex's cumulative counters with distinct raw response counters."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from stockpicker.pickers.session import Tokens

INPUT, OUTPUT = "inputTokens", "outputTokens"
WRITES, READS = "cacheWriteInputTokens", "cachedInputTokens"
KEYS = (INPUT, OUTPUT, WRITES, READS)


def _counters(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {
        key: count
        for key in KEYS
        if isinstance(count := value.get(key), int) and not isinstance(count, bool) and count >= 0
    }


@dataclass(frozen=True)
class _Snapshot:
    counts: dict[str, int]
    responses: int


@dataclass
class Usage:
    total: dict[str, int] = field(default_factory=dict)
    responses: dict[str, dict[str, int]] = field(default_factory=dict)
    _snapshots: list[_Snapshot] = field(default_factory=list)

    def cumulative(self, value: object) -> None:
        counts = _counters(value)
        for key, count in counts.items():
            self.total[key] = max(count, self.total.get(key, 0))
        if _has_input(counts):
            self._snapshots.append(_Snapshot(counts, len(self.responses)))

    def response(self, response_id: str, value: object) -> None:
        self.responses.setdefault(response_id, {}).update(_counters(value))

    def _input_snapshots(self) -> list[_Snapshot]:
        raw = tuple(self.responses.values())
        snapshots: list[_Snapshot] = []
        start = 0
        for snapshot in self._snapshots:
            counts = snapshot.counts
            if OUTPUT not in counts or WRITES not in counts:
                previous = snapshots[-1].counts if snapshots else None
                counts = _extend_counts(previous, counts, raw[start : snapshot.responses]) | counts
            snapshots.append(_Snapshot(counts, snapshot.responses))
            start = snapshot.responses
        return snapshots

    def _finished_responses(self, snapshots: list[_Snapshot]) -> dict[str, int]:
        """Add raw observations after a verified cumulative boundary."""
        if not snapshots:
            return {}
        anchor = snapshots[-1]
        raw = tuple(self.responses.values())
        before, after = raw[: anchor.responses], raw[anchor.responses :]
        if not after or not _at_boundary(before, snapshots):
            return {}
        paired = [response for response in after if _has_input(response)]
        if paired:
            counts = _sum_counters((anchor.counts, *paired))
            snapshots.append(_Snapshot(counts, len(raw)))
        return _sum_counters((anchor.counts, *after))

    def _fresh(
        self,
        observed: Mapping[str, int],
        raw: Mapping[str, int],
        snapshots: Sequence[_Snapshot],
    ) -> int | None:
        writes = observed.get(WRITES)
        paired = [response for response in self.responses.values() if _has_input(response)]
        cumulative = next(
            (s for s in reversed(snapshots) if _covers_input(s.counts, observed)), None
        )
        if cumulative is not None and WRITES in cumulative.counts:
            return _fresh_input(cumulative.counts, cumulative.counts[WRITES])
        if len(paired) == len(self.responses) and _covers_input(raw, observed):
            if all(WRITES in response for response in paired):
                return _fresh_input(raw, raw.get(WRITES))
            return _comparable_fresh(raw, raw, snapshots, writes)
        if cumulative is not None:
            covered = tuple(self.responses.values())[: cumulative.responses]
            covered_counts = _sum_counters(r for r in covered if _has_input(r))
            return _comparable_fresh(cumulative.counts, covered_counts, snapshots, writes)
        return None

    def _partial_fresh(
        self, writes: int | None, raw_writes: int, snapshots: Sequence[_Snapshot]
    ) -> list[int]:
        # An unassigned cumulative write may belong to a response with no write count.
        unassigned = (writes or 0) > raw_writes
        raw = [
            fresh
            for response in self.responses.values()
            if (not unassigned or WRITES in response)
            and (fresh := _fresh_input(response, response.get(WRITES))) is not None
        ]
        measured = [sum(raw)] if raw else []
        measured.extend(
            fresh
            for snapshot in snapshots
            if (WRITES in snapshot.counts or not writes)
            and (fresh := _fresh_input(snapshot.counts, snapshot.counts.get(WRITES))) is not None
        )
        return measured

    def tokens(self) -> Tokens:
        raw = _sum_counters(self.responses.values())
        snapshots = self._input_snapshots()
        finished = self._finished_responses(snapshots)
        totals = (self.total, raw, finished, *(s.counts for s in snapshots))
        observed = {
            key: count
            for key in KEYS
            if (count := max((s[key] for s in totals if key in s), default=None)) is not None
        }
        fresh = self._fresh(observed, raw, snapshots)
        if fresh is None:
            known = self._partial_fresh(observed.get(WRITES), raw.get(WRITES, 0), snapshots)
            fresh = max(known, default=None)
        return Tokens(
            fresh,
            observed.get(OUTPUT),
            observed.get(WRITES),
            observed.get(READS),
        )


def _extend_counts(
    previous: Mapping[str, int] | None,
    current: Mapping[str, int],
    responses: Sequence[Mapping[str, int]],
) -> dict[str, int]:
    """Extend measured counts with raw responses that account for the new input."""
    earlier = previous if previous is not None else dict.fromkeys(KEYS, 0)
    if previous is not None and not responses and _covers_input(earlier, current):
        return {key: earlier[key] for key in (OUTPUT, WRITES) if key in earlier}
    if not responses or not all(_has_input(response) for response in responses):
        return {}
    raw = _sum_counters(responses)
    if any(raw[key] != current[key] - earlier[key] for key in (INPUT, READS)):
        return {}
    return {
        key: earlier[key] + raw.get(key, 0)
        for key in (OUTPUT, WRITES)
        if key in earlier and (previous is not None or key in raw)
    }


def _at_boundary(before: Sequence[Mapping[str, int]], snapshots: Sequence[_Snapshot]) -> bool:
    anchor = snapshots[-1].counts
    if all(_has_input(r) for r in before) and _covers_input(_sum_counters(before), anchor):
        return True
    if len(snapshots) == 1:
        return False
    earlier = snapshots[-2]
    window = before[earlier.responses :]
    delta = {key: anchor[key] - earlier.counts[key] for key in (INPUT, READS)}
    return all(_has_input(r) for r in window) and _covers_input(_sum_counters(window), delta)


def _comparable_fresh(
    scope: Mapping[str, int],
    raw: Mapping[str, int],
    snapshots: Sequence[_Snapshot],
    writes: int | None,
) -> int | None:
    """Subtract writes that fit the input when the evidence gives one write total."""
    from_snapshots = max(
        (
            s.counts[WRITES]
            for s in snapshots
            if WRITES in s.counts and _within_input(s.counts, scope)
        ),
        default=0,
    )
    from_responses = raw.get(WRITES, 0) if _within_input(raw, scope) else 0
    if from_snapshots and from_responses:
        return None
    comparable = max(from_snapshots, from_responses)
    return _fresh_input(scope, comparable) if comparable == (writes or 0) else None


def _sum_counters(responses: Iterable[Mapping[str, int]]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for response in responses:
        for key, count in response.items():
            totals[key] = totals.get(key, 0) + count
    return totals


def _has_input(counters: Mapping[str, int]) -> bool:
    return INPUT in counters and READS in counters


def _covers_input(counters: Mapping[str, int], observed: Mapping[str, int]) -> bool:
    return (
        _has_input(counters)
        and counters[INPUT] == observed.get(INPUT)
        and counters[READS] == observed.get(READS)
    )


def _within_input(counters: Mapping[str, int], scope: Mapping[str, int]) -> bool:
    return (
        _has_input(counters) and counters[INPUT] <= scope[INPUT] and counters[READS] <= scope[READS]
    )


def _fresh_input(counters: Mapping[str, int], writes: int | None) -> int | None:
    if not _has_input(counters):
        return None
    uncached = counters[INPUT] - counters[READS] - (writes or 0)
    return uncached if uncached >= 0 else None
