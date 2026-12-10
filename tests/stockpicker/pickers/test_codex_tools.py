"""Offline checks for the production Codex role and workspace boundary."""

import os
from pathlib import Path

import pytest

from stockpicker.pickers.codex_tools import (
    READ,
    WEB_FETCH,
    WEB_SEARCH,
    WRITE,
    Files,
    Role,
    Tool,
    role_tools,
)


def test_file_access_rejects_outside_paths_links_and_special_files(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("sentinel", encoding="utf-8")
    (workspace / "escape.txt").symlink_to(outside)
    (workspace / "escape").symlink_to(tmp_path, target_is_directory=True)
    os.link(outside, workspace / "hardlink.txt")
    os.mkfifo(workspace / "fifo")
    files = Files(workspace)
    assert files.write({"path": "input.txt", "text": "fixture"}, 0) == "written"
    assert files.read({"path": "input.txt"}, 0) == "fixture"
    for path in (
        str(outside),
        "../outside.txt",
        "escape.txt",
        "escape/outside.txt",
        "hardlink.txt",
        "fifo",
    ):
        with pytest.raises((OSError, ValueError)):
            files.read({"path": path}, 0)
        with pytest.raises((OSError, ValueError)):
            files.write({"path": path, "text": "changed"}, 0)
    assert outside.read_text(encoding="utf-8") == "sentinel"


@pytest.mark.parametrize(
    ("role", "names"),
    [
        (Role.PICKER, {READ, WRITE}),
        (Role.RESEARCHER, {WRITE, WEB_SEARCH, WEB_FETCH}),
        (Role.REVIEWER, {READ, WRITE, WEB_FETCH}),
        (Role.CLAIM, set()),
    ],
)
def test_tools_are_filtered_by_role(tmp_path: Path, role: Role, names: set[str]) -> None:
    extra = Tool("fixture", ("url",), lambda args, deadline: "fixture result")
    web = {WEB_FETCH: extra, WEB_SEARCH: extra, "exec_command": extra}
    assert set(role_tools(role, Files(tmp_path), web)) == names
