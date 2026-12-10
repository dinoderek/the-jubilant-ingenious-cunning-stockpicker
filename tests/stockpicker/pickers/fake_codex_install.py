"""Install the fake Codex subprocess used by adapter and picker tests."""

import sys
from pathlib import Path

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
