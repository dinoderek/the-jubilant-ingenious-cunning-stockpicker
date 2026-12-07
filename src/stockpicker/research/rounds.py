"""A product's rounds, and what its output records of their review.

A round is one try at a product (`stockpicker.research.collect`). Its output keeps
each reviewed round's tally (`tally`), the last round's verdicts (`verdict_rows`),
and every round's sample disagreements (`disagreements`), so one found in a round
that was run again is not lost (`stockpicker.research.outputs`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stockpicker.core.timeutil import format_instant
from stockpicker.research import review
from stockpicker.research.citations import Checked, Kept
from stockpicker.research.researcher import Attempt
from stockpicker.research.review import Given, Verdict


@dataclass(frozen=True)
class Round:
    """One try at a product: the researcher's sessions, the mechanical check's verdict on
    what it wrote, the fetch results the session that wrote it recorded, what the
    reviewer was given of each item's source, its sessions, its verdicts, and the
    product after review. Each is empty or None once an earlier step gave nothing to go
    on."""

    research: Sequence[Attempt]
    checked: Checked | None = None
    evidence: Sequence[Mapping[str, str]] = ()
    givens: Sequence[Given] = ()
    review: Sequence[Attempt] = ()
    verdicts: Sequence[Verdict] = ()
    final: Checked | None = None

    @property
    def items(self) -> list[Kept]:
        """The items the reviewer was asked about."""
        return [] if self.checked is None else review.items_of(self.checked)

    @property
    def written(self) -> int:
        """How many items the researcher wrote."""
        return 0 if self.checked is None else len(self.checked.drops) + len(self.items)

    @property
    def lossy(self) -> bool:
        """Whether both steps together dropped more than half the items written."""
        return self.final is not None and 2 * len(self.final.drops) > self.written

    def judged(self) -> list[tuple[Kept, Given, Verdict]]:
        """Each item with what the reviewer was given of it and its verdict; empty if no
        reviewer gave a usable one."""
        if not self.verdicts:
            return []
        return list(zip(self.items, self.givens, self.verdicts, strict=True))


def tally(rounds: Sequence[Round]) -> list[dict[str, int]]:
    """Each round that was reviewed: the items it wrote, dropped and had judged; those
    judged given a record of their source, or given it as verified; those whose source
    the reviewer checked on the record alone or by a fetch; and those sampled."""
    tallied = []
    for one in rounds:
        if one.final is None:
            continue
        checked = [verdict.checked for verdict in one.verdicts]
        tallied.append(
            {
                "items": one.written,
                "dropped": len(one.final.drops),
                "reviewed": len(one.items),
                "recorded": sum(given.record is not None for given in one.givens),
                "verified": sum(given.verified is not None for given in one.givens),
                "on_record": checked.count(review.RECORD),
                "fetched": checked.count(review.FETCH),
                "sampled": sum(given.sampled for given in one.givens),
            }
        )
    return tallied


def verdict_rows(last: Round) -> list[dict[str, str | None]]:
    """The reviewer's verdict on each item it judged in the last round, with its source
    and when an earlier review confirmed it, if it was given so."""
    return [
        {
            "section": kept.item.section,
            **kept.source.to_data(),
            **verdict.to_data(),
            "verified": _instant(given.verified),
        }
        for kept, given, verdict in last.judged()
    ]


def disagreements(rounds: Sequence[Round]) -> list[dict[str, Any]]:
    """Each sampled item, of any round, whose page disagreed with its evidence: the item
    and its source, the record or verification it came with, what differs, and the
    verdict the page earned it."""
    return [
        {
            "round": number,
            "section": kept.item.section,
            "text": kept.item.text,
            **kept.source.to_data(),
            "record": given.record,
            "verified": _instant(given.verified),
            "difference": verdict.difference,
            "source": verdict.to_data()["source"],
            "verdict": verdict.to_data()["verdict"],
        }
        for number, one in enumerate(rounds, start=1)
        for kept, given, verdict in one.judged()
        if verdict.agreement == review.DISAGREES
    ]


def _instant(at: datetime | None) -> str | None:
    return None if at is None else format_instant(at)
