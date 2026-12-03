from pathlib import Path

import pytest

from devtools.checks import imports
from tests.conftest import write

RULES = """\
# comment
layer\tcore\tapp.core
layer\tdomain\tapp.data,app.ledger
layer\tcli\tapp.cli
forbid\tapp\ttool
forbid\ttool\tapp
"""
ARGS = ["--package", "src/app", "--package", "tool"]


def fixture(tmp_path: Path, files: dict[str, str], rules: str = RULES) -> Path:
    base = {
        imports.RULES: rules,
        "src/app/__init__.py": "",
        "src/app/core/__init__.py": "",
        "src/app/core/types.py": "",
        "src/app/data/__init__.py": "from app.core import types\n",
        "src/app/ledger/__init__.py": "",
        "src/app/cli/__init__.py": "import app.data\nfrom ..ledger import x\n",
        "tool/__init__.py": "",
    }
    return write(tmp_path, {**base, **files})


def test_a_clean_tree_passes(tmp_path: Path) -> None:
    assert imports.check(fixture(tmp_path, {}), ARGS) == []


def test_an_import_against_the_layer_order_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"src/app/core/types.py": "from app.ledger import book\n"})
    assert imports.check(root, ARGS) == [
        "src/app/core/types.py: layer: app.core.types (core) imports app.ledger (domain);"
        " layers run one way"
    ]


def test_an_import_under_type_checking_counts(tmp_path: Path) -> None:
    source = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import app.ledger\n"
    root = fixture(tmp_path, {"src/app/core/types.py": source})
    assert imports.check(root, ARGS)[0].startswith("src/app/core/types.py: layer:")


def test_a_relative_import_resolves(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"src/app/core/types.py": "from .. import ledger\n"})
    assert "imports app.ledger (domain)" in imports.check(root, ARGS)[0]


def test_an_import_cycle_fails(tmp_path: Path) -> None:
    root = fixture(
        tmp_path,
        {
            "src/app/core/a.py": "from app.core import b\n",
            "src/app/core/b.py": "import app.core.a\n",
        },
    )
    assert imports.check(root, ARGS) == [
        "src/app/core/a.py: cycle: module cycle: app.core.a -> app.core.b"
    ]


def test_a_cycle_between_packages_of_one_layer_fails(tmp_path: Path) -> None:
    root = fixture(
        tmp_path,
        {
            "src/app/data/feed.py": "from app.ledger import book\n",
            "src/app/ledger/book.py": "",
            "src/app/ledger/post.py": "from app.data import feed\n",
        },
    )
    assert imports.check(root, ARGS) == [
        "src/app/data/__init__.py: cycle: package cycle: app.data -> app.ledger"
    ]


def test_a_forbidden_import_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"tool/run.py": "from app.core import types\n"})
    assert imports.check(root, ARGS) == ["tool/run.py: forbid: tool.run imports app.core.types"]


def test_a_module_in_no_layer_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"src/app/report.py": ""})
    assert imports.check(root, ARGS) == ["src/app/report.py: layer: app.report is in no layer"]


def test_the_top_package_imports_nothing_first_party(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"src/app/__init__.py": "from app import core\nimport os\n"})
    assert imports.check(root, ARGS) == ["src/app/__init__.py: layer: app imports app.core"]


def test_a_rule_matching_no_module_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {}, RULES + "layer\textra\tapp.missing\n")
    assert imports.check(root, ARGS) == [f"{imports.RULES}: app.missing matches no module"]


def test_a_malformed_rule_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {}, "allow\tapp\tapp.core\n")
    assert imports.check(root, ARGS)[0].startswith("import-rules.tsv:1:")


def test_the_baseline_tolerates_its_rows(tmp_path: Path) -> None:
    root = fixture(
        tmp_path,
        {
            "src/app/core/types.py": "import app.ledger\n",
            imports.BASELINE: "src/app/core/types.py\tlayer\t1\n",
        },
    )
    assert imports.check(root, ARGS) == []


@pytest.mark.parametrize(
    ("graph", "expected"),
    [
        ({"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}, [["a", "b", "c"]]),
        ({"a": {"b"}, "b": set()}, []),
        ({"a": {"b"}, "b": {"a"}, "c": {"d"}, "d": {"c"}}, [["a", "b"], ["c", "d"]]),
    ],
)
def test_cycles(graph: dict[str, set[str]], expected: list[list[str]]) -> None:
    assert imports.cycles(graph) == expected
