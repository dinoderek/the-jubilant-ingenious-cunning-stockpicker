"""The `versions` lane: version pins agree, and the gates run on the pinned Python.

`pyproject.toml` and `uv.lock` are the only version sources. `requires-python`
pins one minor version (`==X.Y.*`); every direct dependency is pinned with
`==` to the version uv.lock holds; nothing else names a Python version, not
even a tool's target (ruff infers it from requires-python, mypy uses the
running interpreter).
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from typing import Any

PIN = re.compile(r"^==(\d+)\.(\d+)\.\*$")
REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*?)\s*(;.*)?$")
WORKFLOW_PYTHON = re.compile(r"^\s*-?\s*python-version\s*:", re.MULTILINE)


def normalize(name: str) -> str:
    """A package name in PEP 503 form."""
    return re.sub(r"[-_.]+", "-", name).lower()


def load(path: Path) -> dict[str, Any]:
    """A TOML file's contents."""
    with path.open("rb") as handle:
        return tomllib.load(handle)


def pinned_python(project: dict[str, Any]) -> tuple[int, int] | None:
    """The (major, minor) pyproject pins, or None when it pins none."""
    match = PIN.match(str(project.get("project", {}).get("requires-python", "")))
    return (int(match[1]), int(match[2])) if match else None


def interpreter_errors(root: Path, running: tuple[int, int] | None = None) -> list[str]:
    """Whether this interpreter is the pinned Python."""
    pin = pinned_python(load(root / "pyproject.toml"))
    if pin is None:
        return ["pyproject.toml: requires-python must pin one minor version, as ==X.Y.*"]
    now = running or (sys.version_info.major, sys.version_info.minor)
    if now != pin:
        return [
            f"running Python {now[0]}.{now[1]}, but pyproject.toml pins {pin[0]}.{pin[1]};"
            " run through ./dev, which uses the pinned Python"
        ]
    return []


def requirements(project: dict[str, Any]) -> list[str]:
    """Every direct requirement: runtime dependencies and every dependency group."""
    found = [str(r) for r in project.get("project", {}).get("dependencies", [])]
    for group in project.get("dependency-groups", {}).values():
        found += [str(r) for r in group if isinstance(r, str)]
    return found


def pin_errors(project: dict[str, Any], lock: dict[str, Any]) -> list[str]:
    """Direct requirements that are not ==-pinned or disagree with uv.lock."""
    locked = {normalize(p["name"]): str(p.get("version", "")) for p in lock.get("package", [])}
    errors: list[str] = []
    for requirement in requirements(project):
        match = REQUIREMENT.match(requirement)
        spec = match[3] if match else ""
        if match is None or not spec.startswith("==") or "," in spec:
            errors.append(f"pyproject.toml: {requirement!r} must be pinned as name==version")
            continue
        name, version = normalize(match[1]), spec.removeprefix("==").strip()
        if locked.get(name) != version:
            have = locked.get(name, "nothing")
            errors.append(
                f"pyproject.toml pins {name}=={version} but uv.lock has {have}; run uv lock"
            )
    return errors


def errors(root: Path, running: tuple[int, int] | None = None) -> list[str]:
    """Every version disagreement in the repository at root."""
    project = load(root / "pyproject.toml")
    if not (root / "uv.lock").exists():
        return ["uv.lock is missing; run uv lock"]
    lock = load(root / "uv.lock")
    found = interpreter_errors(root, running)
    wanted = project.get("project", {}).get("requires-python")
    if lock.get("requires-python") != wanted:
        found.append(
            f"uv.lock requires-python {lock.get('requires-python')!r} differs from"
            f" pyproject.toml's {wanted!r}; run uv lock"
        )
    found += pin_errors(project, lock)
    tools = project.get("tool", {})
    for key, value in (
        ("tool.ruff target-version", tools.get("ruff", {}).get("target-version")),
        ("tool.mypy python_version", tools.get("mypy", {}).get("python_version")),
    ):
        if value is not None:
            found.append(
                f"pyproject.toml: {key} pins a Python; remove it, requires-python is the pin"
            )
    if (root / ".python-version").exists():
        found.append(".python-version: remove it; pyproject.toml's requires-python is the only pin")
    workflows = root / ".github" / "workflows"
    for workflow in sorted(workflows.glob("*.y*ml")) if workflows.is_dir() else []:
        if WORKFLOW_PYTHON.search(workflow.read_text(encoding="utf-8")):
            found.append(
                f"{workflow.relative_to(root).as_posix()}: names a python-version;"
                " let uv pick the pinned one"
            )
    return found


def check(root: Path, args: list[str]) -> list[str]:
    """The lane's entry point."""
    del args
    return errors(root)
