"""Tools served by Stockpicker, scoped to a disposable workspace and a session role."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from stockpicker.pickers.codex_stdio import Event

MAX_FILE_BYTES = 1024 * 1024
READ, WRITE = "Read", "Write"
WEB_SEARCH, WEB_FETCH = "WebSearch", "WebFetch"


class Role(StrEnum):
    PICKER = "picker"
    RESEARCHER = "researcher"
    REVIEWER = "reviewer"
    CLAIM = "claim"


@dataclass(frozen=True)
class Tool:
    """A tool with string arguments and a text response. Its runner receives the
    monotonic deadline and should bound any external operations by it."""

    description: str
    fields: tuple[str, ...]
    run: Callable[[Mapping[str, str], float], str]

    def definition(self, name: str) -> Event:
        return {
            "type": "function",
            "name": name,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": {key: {"type": "string"} for key in self.fields},
                "required": list(self.fields),
                "additionalProperties": False,
            },
        }


@dataclass
class Files:
    """File-tool writes are staged and shadow on-disk inputs until the session ends."""

    workspace: Path
    written: dict[str, str] = field(default_factory=dict)

    @contextmanager
    def _parent(self, path: Path) -> Iterator[int]:
        if not path.parts or path.is_absolute() or ".." in path.parts:
            raise ValueError("path outside workspace")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.workspace, flags)
        try:
            for part in path.parts[:-1]:
                parent = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = parent
            yield fd
        finally:
            os.close(fd)

    def read(self, args: Mapping[str, str], deadline: float) -> str:
        path = Path(args["path"])
        with self._parent(path) as parent:
            if str(path) in self.written:
                return self.written[str(path)]
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
                _regular(os.fstat(stream.fileno()))
                data = stream.read(MAX_FILE_BYTES + 1)
        return _file_text(data)

    def write(self, args: Mapping[str, str], deadline: float) -> str:
        path, content = Path(args["path"]), args["text"]
        _file_text(content.encode("utf-8"))
        with self._parent(path) as parent:
            try:
                existing = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                _regular(existing)
        self.written[str(path)] = content
        return "written"


def _regular(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("path must be a regular file without links")


def _file_text(data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("workspace file exceeds the size limit")
    return data.decode("utf-8")


def role_tools(role: Role, files: Files, web: Mapping[str, Tool]) -> dict[str, Tool]:
    if role is Role.CLAIM:
        return {}
    tools = {WRITE: Tool("Write UTF-8 text to a workspace file.", ("path", "text"), files.write)}
    if role in (Role.PICKER, Role.REVIEWER):
        tools[READ] = Tool("Read a UTF-8 workspace file.", ("path",), files.read)
    if role in (Role.RESEARCHER, Role.REVIEWER) and WEB_FETCH in web:
        tools[WEB_FETCH] = web[WEB_FETCH]
    if role is Role.RESEARCHER and WEB_SEARCH in web:
        tools[WEB_SEARCH] = web[WEB_SEARCH]
    return tools
