"""Which items are sampled: a share of those with evidence, chosen from their content."""

from stockpicker.research.citations import Item, Kept, Source
from stockpicker.research.evidence import Records
from stockpicker.research.products import NEWS
from stockpicker.research.review import Given, given
from stockpicker.research.sample import chosen
from stockpicker.research.verified import Verified
from tests.stockpicker.research.test_review import EARLIER


def item(number: int, text: str = "A fact", published: str = "2026-11-30") -> Kept:
    url = f"https://example.com/{number}"
    return Kept(
        Item(NEWS, f"- {text} {number}. [source: news {published} {url}]"),
        Source("news", published, url),
    )


ITEMS = [item(n) for n in range(5000)]


def test_one_item_in_so_many_is_chosen_and_always_the_same_ones() -> None:
    first = [chosen(kept, 5) for kept in ITEMS]
    assert first == [chosen(item(n), 5) for n in range(5000)]
    assert 0.18 < sum(first) / len(first) < 0.22
    assert 0.08 < sum(chosen(kept, 10) for kept in ITEMS) / len(ITEMS) < 0.12
    assert all(chosen(kept, 1) for kept in ITEMS)


def test_the_choice_is_made_from_the_items_text_and_source() -> None:
    base = [chosen(item(n), 2) for n in range(100)]
    assert [chosen(item(n, text="Another fact"), 2) for n in range(100)] != base
    assert [chosen(item(n, published="2026-11-29"), 2) for n in range(100)] != base


def test_only_an_item_with_a_record_or_verified_is_ever_sampled() -> None:
    items = [item(1), item(2), item(3)]
    records = Records([{"url": items[0].source.url, "prompt": "", "text": "Published."}])
    second = items[1].source
    verified = Verified({("example.com/2", second.published, second.kind): EARLIER})
    assert given(items, records, verified, 1) == [
        Given("Published.", sampled=True),
        Given(verified=EARLIER, sampled=True),
        Given(),  # no evidence: it has to be fetched anyway
    ]
    assert not any(one.sampled for one in given(items, records, verified))


def test_given_samples_the_items_the_choice_names() -> None:
    items = ITEMS[:200]
    records = Records([{"url": k.source.url, "prompt": "", "text": "x"} for k in items])
    sampled = [one.sampled for one in given(items, records, Verified(), 5)]
    assert sampled == [chosen(kept, 5) for kept in items]
    assert 0 < sum(sampled) < len(items)
