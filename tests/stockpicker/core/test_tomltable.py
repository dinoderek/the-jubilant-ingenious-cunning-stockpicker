from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from stockpicker.core.tomltable import ConfigError, Table

SOURCE = Path("exp/experiment.toml")


def table(**data: object) -> Table:
    return Table(data, SOURCE)


def test_reads_typed_keys() -> None:
    t = table(s="x", b=True, i=3, n=0.1, d="1h30m", xs=["a", "b"], c="low", sub={"k": "v"})
    assert t.text("s") == "x"
    assert t.boolean("b") is True
    assert t.integer("i", 1) == 3
    assert t.number("n") == Decimal("0.1")
    assert t.duration("d") == timedelta(hours=1, minutes=30)
    assert t.strings("xs") == ("a", "b")
    assert t.choice("c", ("low", "high")) == "low"
    assert t.table("sub").text("k") == "v"
    t.done()


@pytest.mark.parametrize(
    ("read", "data", "message"),
    [
        (lambda t: t.text("k"), {}, "k: missing"),
        (lambda t: t.text("k"), {"k": ""}, "non-empty string"),
        (lambda t: t.text("k"), {"k": 3}, "non-empty string"),
        (lambda t: t.boolean("k"), {"k": "yes"}, "true or false"),
        (lambda t: t.integer("k", 1), {"k": 0}, "at least 1"),
        (lambda t: t.integer("k", 0), {"k": True}, "whole number"),
        (lambda t: t.integer("k", 0), {"k": 1.5}, "whole number"),
        (lambda t: t.number("k"), {"k": "1"}, "expected a number"),
        (lambda t: t.number("k"), {"k": False}, "expected a number"),
        (lambda t: t.number("k"), {"k": float("nan")}, "expected a finite number"),
        (lambda t: t.number("k"), {"k": float("-inf")}, "expected a finite number"),
        (lambda t: t.duration("k"), {"k": 5}, "duration string"),
        (lambda t: t.duration("k"), {"k": "5 minutes"}, "got '5 minutes'"),
        (lambda t: t.strings("k"), {"k": []}, "non-empty list"),
        (lambda t: t.strings("k"), {"k": [1]}, "non-empty list"),
        (lambda t: t.choice("k", ("a", "b")), {"k": "c"}, "one of a, b"),
        (lambda t: t.table("k"), {"k": 1}, "expected a table"),
        (lambda t: t.instant("k"), {"k": 5}, "expected an instant"),
        (lambda t: t.instant("k"), {"k": "2026-12-03T21:15:00+01:00"}, "must end in Z"),
        (lambda t: t.instant("k"), {"k": "yesterdayZ"}, "not an ISO 8601"),
        (lambda t: t.tables("k"), {"k": []}, "non-empty list of tables"),
        (lambda t: t.tables("k"), {"k": [{"a": 1}, 2]}, "non-empty list of tables"),
    ],
)
def test_bad_values_raise_a_config_error_naming_file_and_key(
    read: Callable[[Table], object], data: dict[str, object], message: str
) -> None:
    with pytest.raises(ConfigError, match=message) as error:
        read(table(**data))
    assert str(error.value).startswith(f"{SOURCE}: k: ")


def test_unknown_keys_are_rejected_with_their_dotted_path() -> None:
    t = Table({"a": {"b": 1, "extra": 2}}, SOURCE)
    inner = t.table("a")
    inner.integer("b", 0)
    with pytest.raises(ConfigError, match=r"experiment.toml: a.extra: unknown key"):
        inner.done()


def test_errors_inside_a_nested_table_carry_the_dotted_path() -> None:
    inner = Table({"a": {}}, SOURCE).table("a")
    with pytest.raises(ConfigError, match=r"a\.b: missing"):
        inner.text("b")


def test_rest_takes_every_unread_key_and_the_table_says_where_it_is() -> None:
    t = Table({"kind": "x", "seed": 1, "deep": {"a": 1}}, SOURCE, "baselines.b")
    assert t.text("kind") == "x"
    assert t.rest() == {"seed": 1, "deep": {"a": 1}}
    assert t.rest() == {}
    t.done()
    assert (t.source, t.path) == (SOURCE, "baselines.b")


def test_reads_an_instant_a_list_of_tables_and_an_optional_key() -> None:
    t = table(at="2026-12-03T21:15:00Z", rows=[{"a": 1}, {"a": 2, "b": 3}])
    assert t.instant("at") == datetime(2026, 12, 3, 21, 15, tzinfo=UTC)
    rows = t.tables("rows")
    assert [row.integer("a", 0) for row in rows] == [1, 2]
    assert ["b" in row for row in rows] == [False, True]
    with pytest.raises(ConfigError, match=r"rows\[1\]\.b: unknown key"):
        rows[1].done()
    t.done()
