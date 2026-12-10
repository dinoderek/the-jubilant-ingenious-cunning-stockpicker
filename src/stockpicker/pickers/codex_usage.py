"""Reconcile Codex's cumulative counters with distinct raw response counters."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from stockpicker.pickers.session import Tokens

KEYS = ("inputTokens", "outputTokens", "cacheWriteInputTokens", "cachedInputTokens")


def _counters(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {
        key: count
        for key in KEYS
        if isinstance(count := value.get(key), int) and not isinstance(count, bool) and count >= 0
    }


@dataclass
class Usage:
    total: dict[str, int] = field(default_factory=dict)
    responses: dict[str, dict[str, int]] = field(default_factory=dict)

    def cumulative(self, value: object) -> None:
        for key, count in _counters(value).items():
            self.total[key] = max(count, self.total.get(key, 0))

    def response(self, response_id: str, value: object) -> None:
        self.responses.setdefault(response_id, {}).update(_counters(value))

    def _counter(self, key: str) -> int | None:
        total = self.total.get(key)
        if self.responses and all(key in response for response in self.responses.values()):
            observed = sum(r[key] for r in self.responses.values())
            return max(observed, total or 0)
        return total

    def tokens(self) -> Tokens:
        total, output, writes, reads = (self._counter(key) for key in KEYS)
        fresh = None
        # Codex's total input includes cache reads and reported cache writes.
        if total is not None and reads is not None:
            uncached = total - reads - (writes or 0)
            if uncached >= 0:
                fresh = uncached
        return Tokens(fresh, output, writes, reads)
