"""Which items the reviewer fetches anyway, to check the evidence it is given.

An item the reviewer could judge on recorded or verified evidence is sampled when
the content ID's hash of its text and cited source (`stockpicker.core.ids`
`digest`) divides by the universe's `sample_one_in`. So one item in that many is
chosen, and always the same ones: a replay samples what the first run did. An item
with no record and not verified is fetched anyway, so it is never sampled
(`stockpicker.research.review.given`).
"""

from __future__ import annotations

from stockpicker.core.ids import HASH_LENGTH, digest
from stockpicker.research.citations import Kept


def chosen(kept: Kept, one_in: int) -> bool:
    """Whether an item is in a sample of one in `one_in`."""
    content = {"text": kept.item.text, **kept.source.to_data()}
    return int(digest(content)[:HASH_LENGTH], 16) % one_in == 0
