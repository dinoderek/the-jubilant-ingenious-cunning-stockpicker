from pathlib import Path

from devtools.checks import filelength
from tests.conftest import write

ARGS = ["--max", "500", "--exclude", "*.md,uv.lock"]


def test_a_file_over_the_limit_fails(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "x = 1\n" * 501, "b.toml": "x = 1\n" * 500})
    assert filelength.check(tmp_path, ARGS) == ["a.py: lines: 501 lines > 500"]


def test_excluded_and_binary_files_are_skipped(tmp_path: Path) -> None:
    write(tmp_path, {"doc.md": "word\n" * 900, "uv.lock": "x\n" * 900})
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00" * 1000)
    assert filelength.check(tmp_path, ARGS) == []


def test_the_baseline_tolerates_its_rows(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "x = 1\n" * 501, filelength.BASELINE: "a.py\tlines\t1\n"})
    assert filelength.check(tmp_path, ARGS) == []
