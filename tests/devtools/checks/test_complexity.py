import textwrap
from pathlib import Path

import pytest

from devtools.checks import complexity
from tests.conftest import write

LIMITS = complexity.Limits(cognitive=25, lines=200, nesting=4, params=5)
ARGS = ["--cognitive", "25", "--lines", "200", "--nesting", "4", "--params", "5"]


def score(source: str) -> complexity.Measure:
    return complexity.measure(textwrap.dedent(source))[0]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(a):\n    return a\n", 0),
        ("def f(a):\n    if a:\n        pass\n", 1),
        (
            "def f(a):\n    if a:\n        pass\n    elif a:\n        pass\n"
            "    else:\n        pass\n",
            3,
        ),
        ("def f(a):\n    if a:\n        pass\n    else:\n        if a:\n            pass\n", 4),
        ("def f(a):\n    for x in a:\n        if x:\n            pass\n", 3),
        ("def f(a):\n    while a:\n        pass\n    else:\n        pass\n", 2),
        ("def f(a, b, c):\n    return a and b and c\n", 1),
        ("def f(a, b, c):\n    return a and b or c\n", 2),
        ("def f(a):\n    return 1 if a else 2\n", 1),
        ("def f(a):\n    for x in a:\n        y = 1 if x else 2\n", 3),
        ("def f(a):\n    return lambda: 1 if a else 2\n", 2),
        (
            "def f(a):\n    try:\n        pass\n    except ValueError:\n        pass\n"
            "    except KeyError:\n        pass\n    finally:\n        pass\n",
            2,
        ),
        ("def f(a):\n    match a:\n        case 1:\n            if a:\n                pass\n", 3),
        ("def f(a):\n    with a:\n        if a:\n            pass\n", 1),
        (
            "def f(a):\n    def g():\n        if a:\n            pass\n"
            "    return [x for x in a if x and a]\n",
            1,
        ),
        ("def f(a):\n    class C:\n        pass\n    return C\n", 0),
    ],
)
def test_cognitive_complexity(source: str, expected: int) -> None:
    assert score(source).cognitive == expected


def test_nested_functions_are_measured_on_their_own() -> None:
    measures = complexity.measure("def f(a):\n    def g():\n        if a:\n            pass\n")
    assert [(m.name, m.cognitive) for m in measures] == [("f", 0), ("f.g", 1)]


def test_nesting_counts_control_blocks_but_not_elif_chains_or_with() -> None:
    source = """\
    def f(a):
        if a:
            pass
        elif a:
            for x in a:
                with x:
                    try:
                        pass
                    except ValueError:
                        while a:
                            pass
        else:
            match a:
                case _:
                    pass
    """
    assert score(source).nesting == 4


def test_params_skip_self_and_cls_but_count_every_other_kind() -> None:
    source = """\
    class C:
        def m(self, a, /, b, *args, c, **kwargs):
            pass

        @classmethod
        def k(cls):
            pass

        @staticmethod
        def s(x):
            pass
    """
    measures = complexity.measure(textwrap.dedent(source))
    assert [(m.name, m.params) for m in measures] == [("C.m", 5), ("C.k", 0), ("C.s", 1)]


def deep(levels: int) -> str:
    lines = ["def f(a):"]
    for level in range(levels):
        lines.append("    " * (level + 1) + "if a:")
    lines.append("    " * (levels + 1) + "pass")
    return "\n".join(lines) + "\n"


def long_function(lines: int) -> str:
    return "def f():\n" + "    x = 1\n" * (lines - 1)


def cognitive(amount: int) -> str:
    return "def f(a):\n" + "    if a:\n        pass\n" * amount


@pytest.mark.parametrize(
    ("rule", "bad", "good"),
    [
        ("cognitive", cognitive(26), cognitive(25)),
        ("lines", long_function(201), long_function(200)),
        ("nesting", deep(5), deep(4)),
        ("params", "def f(a, b, c, d, e, f):\n    pass\n", "def f(a, b, c, d, e):\n    pass\n"),
    ],
)
def test_each_limit_fails_above_it_and_passes_at_it(
    tmp_path: Path, rule: str, bad: str, good: str
) -> None:
    write(tmp_path, {"bad.py": bad, "good.py": good})
    errors = complexity.check(tmp_path, ARGS)
    assert len(errors) == 1
    assert errors[0].startswith(f"bad.py: {rule}: f (line 1): ")


def test_the_baseline_tolerates_its_rows(tmp_path: Path) -> None:
    write(tmp_path, {"bad.py": deep(5), complexity.BASELINE: "bad.py\tnesting\t1\n"})
    assert complexity.check(tmp_path, ARGS) == []


def test_unparsable_files_are_errors(tmp_path: Path) -> None:
    write(tmp_path, {"bad.py": "def f(:\n", "notes.txt": "def f(:\n"})
    assert complexity.check(tmp_path, ARGS)[0].startswith("bad.py: cannot parse")
