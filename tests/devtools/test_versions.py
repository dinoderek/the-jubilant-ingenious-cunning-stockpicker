from pathlib import Path

from devtools.checks import versions
from tests.conftest import write

PYPROJECT = """\
[project]
name = "app"
requires-python = "==3.14.*"
dependencies = ["Some_Lib[extra]==1.2.3", "other==2.0 ; python_version >= '3'"]

[dependency-groups]
dev = ["tool==0.1", {include-group = "more"}]
more = []
"""

LOCK = """\
requires-python = "==3.14.*"

[[package]]
name = "some-lib"
version = "1.2.3"

[[package]]
name = "other"
version = "2.0"

[[package]]
name = "tool"
version = "0.1"
"""

RUNNING = (3, 14)


def fixture(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    return write(tmp_path, {"pyproject.toml": PYPROJECT, "uv.lock": LOCK, **(files or {})})


def test_agreeing_pins_pass(tmp_path: Path) -> None:
    assert versions.errors(fixture(tmp_path), RUNNING) == []


def test_a_pin_that_disagrees_with_the_lock_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"uv.lock": LOCK.replace('"0.1"', '"0.2"')})
    assert versions.errors(root, RUNNING) == [
        "pyproject.toml pins tool==0.1 but uv.lock has 0.2; run uv lock"
    ]


def test_a_requirement_the_lock_lacks_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"pyproject.toml": PYPROJECT.replace('"tool==0.1"', '"new==1"')})
    assert versions.errors(root, RUNNING) == [
        "pyproject.toml pins new==1 but uv.lock has nothing; run uv lock"
    ]


def test_an_unpinned_requirement_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"pyproject.toml": PYPROJECT.replace('"tool==0.1"', '"tool>=0.1"')})
    assert versions.errors(root, RUNNING) == [
        "pyproject.toml: 'tool>=0.1' must be pinned as name==version"
    ]


def test_running_another_python_fails(tmp_path: Path) -> None:
    errors = versions.errors(fixture(tmp_path), (3, 13))
    assert errors == [
        "running Python 3.13, but pyproject.toml pins 3.14; run through ./dev,"
        " which uses the pinned Python"
    ]


def test_an_unpinned_python_fails(tmp_path: Path) -> None:
    unpinned = PYPROJECT.replace('"==3.14.*"', '">=3.14"')
    lock = LOCK.replace('"==3.14.*"', '">=3.14"')
    root = fixture(tmp_path, {"pyproject.toml": unpinned, "uv.lock": lock})
    assert versions.errors(root, RUNNING) == [
        "pyproject.toml: requires-python must pin one minor version, as ==X.Y.*"
    ]


def test_a_lock_for_another_python_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"uv.lock": LOCK.replace('"==3.14.*"', '"==3.13.*"')})
    assert versions.errors(root, RUNNING)[0].startswith("uv.lock requires-python '==3.13.*'")


def test_another_python_version_source_fails(tmp_path: Path) -> None:
    root = fixture(
        tmp_path,
        {
            ".python-version": "3.14\n",
            ".github/workflows/ci.yml": "steps:\n  - with:\n      python-version: '3.14'\n",
        },
    )
    assert versions.errors(root, RUNNING) == [
        ".python-version: remove it; pyproject.toml's requires-python is the only pin",
        ".github/workflows/ci.yml: names a python-version; let uv pick the pinned one",
    ]


def test_a_tool_python_target_fails(tmp_path: Path) -> None:
    targets = '\n[tool.ruff]\ntarget-version = "py314"\n\n[tool.mypy]\npython_version = "3.14"\n'
    root = fixture(tmp_path, {"pyproject.toml": PYPROJECT + targets})
    rest = "pins a Python; remove it, requires-python is the pin"
    assert versions.errors(root, RUNNING) == [
        f"pyproject.toml: tool.ruff target-version {rest}",
        f"pyproject.toml: tool.mypy python_version {rest}",
    ]


def test_a_missing_lock_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path)
    (root / "uv.lock").unlink()
    assert versions.errors(root, RUNNING) == ["uv.lock is missing; run uv lock"]


def test_the_lane_passes_on_this_repository() -> None:
    assert versions.check(Path(__file__).resolve().parents[2], []) == []
