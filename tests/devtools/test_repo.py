import pytest

from devtools import repo
from tests.conftest import REPO


def test_repo_files_lists_tracked_and_untracked_files() -> None:
    listed = repo.files(REPO)
    assert "dev" in listed
    assert "devtools/cli.py" in listed
    assert not any(name.startswith(".venv/") for name in listed)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("out/x.md", True),
        ("a/out/x", True),
        ("cache.pyc", True),
        ("build/x", True),
        ("src/x", False),
    ],
)
def test_is_ignored(path: str, expected: bool) -> None:
    assert repo.is_ignored(path, ["out/", "*.pyc", "/build"]) is expected
