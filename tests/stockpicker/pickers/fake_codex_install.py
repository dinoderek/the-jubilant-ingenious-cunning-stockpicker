"""Install the fake Codex subprocess and read its captured requests."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from stockpicker.pickers import codex_launch

FAKE = Path(__file__).with_name("fake_codex.py")


def install_codex(root: Path, monkeypatch: pytest.MonkeyPatch, scenario: str) -> Path:
    root.mkdir(exist_ok=True)
    binary = root / "codex"
    binary.write_bytes(f"#!{sys.executable}\n".encode() + FAKE.read_bytes())
    binary.chmod(0o700)
    monkeypatch.setattr(codex_launch, "BINARY", str(binary))
    monkeypatch.setenv("OPENAI_API_KEY", "never passed to subprocess")
    (root / "scenario").write_text(scenario, encoding="utf-8")
    return root


def scenario(root: Path, name: str) -> None:
    (root / "scenario").write_text(name, encoding="utf-8")


def requests(root: Path) -> list[dict[str, Any]]:
    log = root / "requests.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
