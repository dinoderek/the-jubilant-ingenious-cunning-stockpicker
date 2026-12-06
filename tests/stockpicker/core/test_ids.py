import pytest

from stockpicker.core.ids import CONTENT_ID, HASH_LENGTH, content_id, digest


def test_the_same_content_gives_the_same_id_whatever_the_key_order() -> None:
    first = content_id("lean", {"model": "sonnet", "effort": "low"})
    assert first == content_id("lean", {"effort": "low", "model": "sonnet"})
    assert first == "lean-" + digest({"effort": "low", "model": "sonnet"})[:HASH_LENGTH]


def test_the_id_matches_the_documented_format() -> None:
    made = content_id("starter", {"symbols": ["AAPL"]})
    match = CONTENT_ID.fullmatch(made)
    assert match is not None
    assert match["name"] == "starter"
    assert len(match["hash"]) == HASH_LENGTH == 8


@pytest.mark.parametrize(
    "changed",
    [
        {"symbols": ["AAPL", "MSFT", "KO"]},
        {"symbols": ["MSFT", "AAPL"]},
        {"symbols": ["AAPL", "MSFT"], "extra": None},
        {"symbol": ["AAPL", "MSFT"]},
    ],
)
def test_any_change_of_content_changes_the_id(changed: dict[str, object]) -> None:
    assert content_id("u", {"symbols": ["AAPL", "MSFT"]}) != content_id("u", changed)


def test_the_name_is_part_of_the_id_and_bytes_hash_as_given() -> None:
    assert content_id("a", b"x") != content_id("b", b"x")
    assert content_id("a", b"x") != content_id("a", b"y")
    assert digest(b"x") == "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"


@pytest.mark.parametrize("name", ["", "Lean", "9lean", "le an", "a" * 49])
def test_a_name_that_is_not_readable_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="ID name"):
        content_id(name, b"x")
