"""Offline checks for the live Codex fixture tool boundary."""

from pathlib import Path

from tests.live.codex_tools import READ, WRITE, FixtureTools


def test_picker_files_are_confined_to_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("sentinel", encoding="utf-8")
    (workspace / "escape.txt").symlink_to(outside)
    picker = FixtureTools(workspace)
    assert picker.call(WRITE, {"path": "input.txt", "text": "fixture"}).success
    assert picker.call(READ, {"path": "input.txt"}).text == "fixture"
    for path in (str(outside), "../outside.txt", "escape.txt"):
        assert not picker.call(READ, {"path": path}).success
        assert not picker.call(WRITE, {"path": path, "text": "changed"}).success
    assert outside.read_text(encoding="utf-8") == "sentinel"


def test_forbidden_tools_and_malformed_arguments_are_rejected(tmp_path: Path) -> None:
    picker = FixtureTools(tmp_path)
    assert not picker.call("exec_command", {"cmd": "echo fixture"}).success
    assert not picker.call("web_search", {"query": "fixture"}).success
    assert not picker.call(READ, {"file": "fixture.txt"}).success
