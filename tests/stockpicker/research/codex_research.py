"""Scripts for the offline research transport."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from stockpicker.core.config import CODEX, Agent
from stockpicker.research import web
from stockpicker.research.products import MARKET_PRODUCT, Product, template
from tests.stockpicker.pickers.fake_codex_install import install_codex

MODEL = "gpt-6-luna"
URL = "https://example.com/fact"
MISSING = "https://example.com/missing"
Call = tuple[str, dict[str, str]]
Script = Sequence[Call] | str


def codex_agent(agent: Agent) -> Agent:
    return replace(agent, backend=CODEX, model=MODEL, effort="low")


def setup(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: Mapping[str, Sequence[Script]],
    *,
    scenario: str = "research",
) -> None:
    install_codex(root, monkeypatch, scenario)
    (root / "claim-answer").write_text("2026-05", encoding="utf-8")
    (root / "research-plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def get(url: str, deadline: float) -> tuple[str, str, str]:
        if url == MISSING:
            raise ValueError("source returned HTTP 404")
        if url.startswith(web.SEARCH_URL):
            return url, "text/html", f'<h2><a href="{URL}">The source</a></h2>'
        return url, "text/plain", "Published 2026-11-30 by Example News. Verified fixture."

    monkeypatch.setattr(web, "_get", get)


def product(
    cutoff: datetime,
    spec: Product = MARKET_PRODUCT,
    subject: str = "",
    *,
    flag: str = "Update: no.",
    cited: str = URL,
) -> Call:
    cite = f"- A checked fact. [source: news 2026-11-30 {cited}]"
    text = template(spec, subject, cutoff).replace("Update: no.", flag)
    for section in spec.sections:
        text = text.replace(f"## {section}\n", f"## {section}\n\n{cite}\n")
    return "Write", {"path": spec.output, "text": text}


def fetch(url: str = URL) -> Call:
    return "WebFetch", {"url": url, "prompt": "What date and publisher does the page show?"}


def review(rows: Sequence[Mapping[str, object]]) -> Call:
    text = json.dumps({"items": [{**row, "id": i} for i, row in enumerate(rows, 1)]})
    return "Write", {"path": "review.json", "text": text}
