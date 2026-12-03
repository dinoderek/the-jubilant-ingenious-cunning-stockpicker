from pathlib import Path

import pytest

from devtools.checks import tools
from tests.conftest import CONFIG, write

CLEAN = '''"""A clean module."""


def double(value: int) -> int:
    """Twice the value."""
    return value * 2
'''


def check_args() -> list[str]:
    return ["--config", str(CONFIG)]


def test_format_fails_on_unformatted_code(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "x=1\n"})
    assert tools.format_check(tmp_path, check_args()) == [
        "a.py: not formatted; run uv run ruff format"
    ]


def test_format_passes_formatted_code(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": CLEAN})
    assert tools.format_check(tmp_path, check_args()) == []


def test_lint_fails_on_a_finding(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "import os\n"})
    errors = tools.lint_check(tmp_path, check_args())
    assert errors == ["a.py: F401: line 1: `os` imported but unused"]


def test_lint_passes_clean_code(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": CLEAN})
    assert tools.lint_check(tmp_path, check_args()) == []


def test_a_suppression_without_a_baseline_row_fails(tmp_path: Path) -> None:
    suppressed = "import os  # " + "noqa: F401\n"
    write(tmp_path, {"a.py": suppressed})
    errors = tools.lint_check(tmp_path, check_args())
    assert errors == ["a.py: suppression: line 1: # " + "noqa: F401"]


def test_a_suppression_with_a_baseline_row_passes(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "a.py": "import os  # " + "noqa: F401\n",
            tools.LINT_BASELINE: "a.py\tsuppression\t1\n",
        },
    )
    assert tools.lint_check(tmp_path, check_args()) == []


def test_suppressions_count_every_form_but_only_in_comments() -> None:
    source = (
        "a = 1  # type: " + "ignore[misc]\n"
        "b = 2  # pragma: " + "no cover\n"
        "c = 3  # fmt: " + "skip\n"
        "d = '# no" + "qa'\n"
    )
    found = tools.suppressions("a.py", source)
    assert [f.message.split(":")[0] for f in found] == ["line 1", "line 2", "line 3"]


def test_suppressions_count_every_tool_directive() -> None:
    source = (
        "a = 1  # pragma " + "no cover\n"
        "# yapf: " + "disable\n"
        "# isort: " + "skip_file\n"
        "# isort: " + "off\n"
    )
    assert len(tools.suppressions("a.py", source)) == 4


def test_suppressions_count_socket_openers() -> None:
    source = (
        "import pytest\n\n\n@pytest.mark." + "enable_socket\n"
        "def test_a(socket_" + "enabled: None) -> None:\n"
        "    pass\n\n\n@pytest.mark." + "allow_hosts(['x'])\n"
        "def test_b() -> None:\n    text = 'enable_socket'\n"
    )
    found = tools.suppressions("t.py", source)
    assert [f.message.split(":")[0] for f in found] == ["line 4", "line 5", "line 9", "line 11"]


def test_a_socket_opener_without_a_baseline_row_fails(tmp_path: Path) -> None:
    marker = "enable" + "_socket"
    source = f"import pytest\n\n\n@pytest.mark.{marker}\ndef test_a() -> None:\n    pass\n"
    write(tmp_path, {"test_a.py": source})
    errors = tools.lint_check(tmp_path, check_args())
    assert errors == [f"test_a.py: suppression: line 4: {marker}"]


@pytest.mark.parametrize(
    "line",
    [
        "# my" + "py: disable-error-code=no-untyped-def",
        "# my" + "py: allow-untyped-defs",
        "# fla" + "ke8: noqa",
        "# ru" + "ff: disable[F401]",
        "# ru" + "ff: enable[F401]",
    ],
)
def test_suppressions_count_whole_file_and_range_directives(line: str) -> None:
    assert len(tools.suppressions("a.py", line + "\nx = 1\n")) == 1


@pytest.mark.parametrize("spelling", ["no cover" + "age", "no branch" + "es", "NO COVER"])
def test_suppressions_count_coverage_pragmas_as_loosely_as_coverage(spelling: str) -> None:
    assert len(tools.suppressions("a.py", f"x = 1  # pragma: {spelling}\n")) == 1


def test_suppressions_count_a_marker_added_by_string() -> None:
    marker = "enable" + "_socket"
    source = f"def pytest_collection_modifyitems(items):\n    items[0].add_marker({marker!r})\n"
    assert [f.message for f in tools.suppressions("conftest.py", source)] == [f"line 2: {marker!r}"]


def test_suppressions_in_stubs_are_counted(tmp_path: Path) -> None:
    write(tmp_path, {"a.pyi": "x: int  # type: " + "ignore\n"})
    errors = tools.lint_check(tmp_path, check_args())
    assert errors == ["a.pyi: suppression: line 1: # type: " + "ignore"]


def test_suppressions_count_typing_opt_outs() -> None:
    source = "import typing\n\n\n@typing." + "no_type_check\ndef f(x):\n    return x\n"
    assert [f.message for f in tools.suppressions("a.py", source)] == ["line 4: no_type_check"]


def test_suppressions_count_opt_out_fixtures_named_as_strings() -> None:
    fixture = "socket" + "_enabled"
    source = (
        f"import pytest\n\n\n@pytest.mark.usefixtures({fixture!r})\ndef test_a() -> None:\n"
        f"    pass\n\n\ndef test_b(request: pytest.FixtureRequest) -> None:\n"
        f"    request.getfixturevalue({fixture!r})\n    print({fixture!r})\n"
    )
    assert [f.message for f in tools.suppressions("t.py", source)] == [
        f"line 4: {fixture!r}",
        f"line 10: {fixture!r}",
        f"line 11: {fixture!r}",
    ]


def test_an_opt_out_fixture_string_without_a_baseline_row_fails(tmp_path: Path) -> None:
    fixture = "socket" + "_enabled"
    source = (
        f"import pytest\n\n\n@pytest.mark.usefixtures({fixture!r})\n"
        "def test_a() -> None:\n    pass\n"
    )
    write(tmp_path, {"test_a.py": source})
    assert tools.lint_check(tmp_path, check_args()) == [
        f"test_a.py: suppression: line 4: {fixture!r}"
    ]


def test_suppressions_skip_files_that_do_not_tokenize() -> None:
    assert tools.suppressions("a.py", "x = (\n") == []


def test_lint_reports_a_ruff_crash(tmp_path: Path) -> None:
    errors = tools.lint_check(tmp_path, ["--config", str(tmp_path / "missing.toml")])
    assert errors[0].startswith("ruff did not report")


def test_format_reports_a_ruff_crash(tmp_path: Path) -> None:
    errors = tools.format_check(tmp_path, ["--config", str(tmp_path / "missing.toml")])
    assert errors[0].startswith("ruff format failed")


def test_types_fails_on_an_untyped_function(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "def double(value):\n    return value * 2\n"})
    errors = tools.types_check(tmp_path, [*check_args(), "a.py"])
    assert len(errors) == 1
    assert errors[0].startswith("a.py: no-untyped-def: line 1:")


def test_types_passes_typed_code(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": CLEAN})
    assert tools.types_check(tmp_path, [*check_args(), "a.py"]) == []


def test_types_baseline_tolerates_its_rows(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "a.py": "def double(value):\n    return value * 2\n",
            tools.TYPES_BASELINE: "a.py\tno-untyped-def\t1\n",
        },
    )
    assert tools.types_check(tmp_path, [*check_args(), "a.py"]) == []


def test_types_reports_a_mypy_crash(tmp_path: Path) -> None:
    errors = tools.types_check(tmp_path, [*check_args(), "missing.py"])
    assert errors[0].startswith("mypy failed")


def test_relative_keeps_paths_outside_root(tmp_path: Path) -> None:
    assert tools.relative(tmp_path, "/elsewhere/a.py") == "/elsewhere/a.py"
    assert tools.relative(tmp_path, "a.py") == "a.py"


def test_suppressions_count_a_coverage_pragma_inside_a_string() -> None:
    source = 'x = """\n# pragma: ' + 'no cover\n"""\n'
    assert [f.message for f in tools.suppressions("a.py", source)] == [
        "line 2: # pragma: " + "no cover"
    ]


def test_suppressions_count_the_socket_plugin_module() -> None:
    module = "pytest" + "_socket"
    source = f"import {module}\n\n\ndef test_a() -> None:\n    {module}._remove_restrictions()\n"
    assert [f.message for f in tools.suppressions("t.py", source)] == [
        f"line 1: {module}",
        f"line 5: {module}",
    ]
