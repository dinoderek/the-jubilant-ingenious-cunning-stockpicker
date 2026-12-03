from pathlib import Path

import pytest

from devtools.checks import suite
from tests.conftest import CONFIG, write

OPENS_A_SOCKET = """\
import socket


def test_opens_a_network_socket() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
"""

FIXTURE_CONFIG = """\
[tool.pytest.ini_options]
pythonpath = ["."]
addopts = ["-p", "no:cacheprovider", "--disable-socket", "--allow-unix-socket"]

[tool.coverage.run]
branch = true
source = ["pkg"]
"""

PACKAGE = """\
def sign(value: int) -> str:
    if value > 0:
        return "positive"
    if value < 0:
        return "negative"
    return "zero"
"""


def totals(lines: tuple[int, int], branches: tuple[int, int]) -> dict[str, int]:
    return {
        "covered_lines": lines[0],
        "num_statements": lines[1],
        "covered_branches": branches[0],
        "num_branches": branches[1],
    }


def test_coverage_below_the_line_minimum_fails() -> None:
    errors = suite.threshold_errors(totals((79, 100), (8, 10)), 80, 80)
    assert errors == ["line coverage 79.0% is below 80%"]


def test_coverage_below_the_branch_minimum_fails() -> None:
    errors = suite.threshold_errors(totals((80, 100), (7, 10)), 80, 80)
    assert errors == ["branch coverage 70.0% is below 80%"]


def test_coverage_at_both_minimums_passes() -> None:
    assert suite.threshold_errors(totals((80, 100), (8, 10)), 80, 80) == []


def test_nothing_to_cover_counts_as_covered() -> None:
    assert suite.percent(0, 0) == 100.0


def test_a_test_that_opens_a_network_socket_fails_under_the_unit_lane(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"test_net.py": OPENS_A_SOCKET})
    errors = suite.unit_check(tmp_path, ["--config", str(CONFIG)])
    assert errors == ["pytest failed (exit 1); its output is above"]
    assert "SocketBlockedError" in capsys.readouterr().out


def test_the_unit_lane_passes_a_passing_suite(tmp_path: Path) -> None:
    write(tmp_path, {"test_ok.py": "def test_ok() -> None:\n    assert True\n"})
    assert suite.unit_check(tmp_path, ["--config", str(CONFIG)]) == []


def test_the_coverage_lane_fails_below_its_minimum(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": FIXTURE_CONFIG,
            "pkg/__init__.py": PACKAGE,
            "tests/test_pkg.py": "from pkg import sign\n\n\ndef test_positive() -> None:\n"
            "    assert sign(1) == 'positive'\n",
        },
    )
    errors = suite.coverage_check(tmp_path, ["--min-lines", "80", "--min-branches", "80"])
    assert errors == [
        "line coverage 50.0% is below 80%",
        "branch coverage 25.0% is below 80%",
    ]


def test_the_coverage_lane_passes_full_coverage(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": FIXTURE_CONFIG,
            "pkg/__init__.py": PACKAGE,
            "tests/test_pkg.py": "from pkg import sign\n\n\ndef test_all() -> None:\n"
            "    assert [sign(1), sign(-1), sign(0)] == ['positive', 'negative', 'zero']\n",
        },
    )
    assert suite.coverage_check(tmp_path, ["--min-lines", "80", "--min-branches", "80"]) == []


def test_the_coverage_lane_fails_when_the_suite_fails(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": FIXTURE_CONFIG,
            "test_bad.py": "def test_bad() -> None:\n    raise ValueError\n",
        },
    )
    errors = suite.coverage_check(tmp_path, ["--min-lines", "80", "--min-branches", "80"])
    assert errors == ["pytest failed (exit 1); its output is above"]


def test_a_live_lane_lifts_the_socket_block_for_the_files_it_names(tmp_path: Path) -> None:
    write(tmp_path, {"live_net.py": OPENS_A_SOCKET.replace("def test_", "def test_live_")})
    assert suite.live_check(tmp_path, ["--config", str(CONFIG), "live_net.py"]) == []


def test_a_live_lane_fails_when_a_live_test_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, {"live_bad.py": "def test_bad() -> None:\n    raise ValueError\n"})
    errors = suite.live_check(tmp_path, ["--config", str(CONFIG), "live_bad.py"])
    assert errors == ["pytest failed (exit 1); its output is above"]
    assert "ValueError" in capsys.readouterr().out


def test_a_live_lane_that_names_no_file_fails(tmp_path: Path) -> None:
    assert suite.live_check(tmp_path, ["--config", str(CONFIG)]) == [
        "name the live test files to run"
    ]


def test_the_unit_lane_does_not_collect_live_files(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "tests/live/live_net.py": OPENS_A_SOCKET,
            "tests/test_ok.py": "def test_ok() -> None:\n    assert True\n",
        },
    )
    assert suite.unit_check(tmp_path, ["--config", str(CONFIG)]) == []
