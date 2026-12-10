"""Fixture-only tools for the live Codex contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

READ = "read_fixture"
WRITE = "write_fixture"
TOOL_ARGUMENTS = {
    READ: ("Read a UTF-8 fixture file in the workspace.", ("path",)),
    WRITE: ("Write UTF-8 text to a fixture file in the workspace.", ("path", "text")),
}


def definitions() -> list[dict[str, Any]]:
    specs = []
    for name, (description, fields) in TOOL_ARGUMENTS.items():
        schema = {
            "type": "object",
            "properties": {key: {"type": "string"} for key in fields},
            "required": list(fields),
            "additionalProperties": False,
        }
        specs.append(
            {"type": "function", "name": name, "description": description, "inputSchema": schema}
        )
    return specs


@dataclass(frozen=True)
class Call:
    tool: str
    arguments: dict[str, str]
    success: bool
    text: str

    def response(self) -> dict[str, Any]:
        return {"success": self.success, "contentItems": [{"type": "inputText", "text": self.text}]}


@dataclass
class FixtureTools:
    workspace: Path
    calls: list[Call] = field(default_factory=list)

    def path(self, path: str) -> Path:
        relative = Path(path)
        root = self.workspace.resolve(strict=True)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("path outside workspace")
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ValueError("path outside workspace")
        return target

    def call(self, name: str, arguments: dict[str, str]) -> Call:
        try:
            text = self.run(name, arguments)
        except (KeyError, OSError, ValueError) as error:
            result = Call(name, arguments, False, str(error))
        else:
            result = Call(name, arguments, True, text)
        self.calls.append(result)
        return result

    def run(self, name: str, args: dict[str, str]) -> str:
        if name not in TOOL_ARGUMENTS:
            raise ValueError("tool unavailable for the picker")
        _, fields = TOOL_ARGUMENTS[name]
        if set(args) != set(fields) or not all(isinstance(value, str) for value in args.values()):
            raise ValueError("invalid fixture arguments")
        if name == READ:
            return self.path(args["path"]).read_text(encoding="utf-8")
        self.path(args["path"]).write_text(args["text"], encoding="utf-8")
        return "written"
