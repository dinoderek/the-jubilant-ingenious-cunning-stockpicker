from pathlib import Path

import pytest

from devtools.checks import docs
from tests.conftest import write

OWNS = "> **Owns:** {what}. **Not here:** the rest."

AGENTS = f"""\
# AGENTS.md

{OWNS.format(what="the rules")}

Run `./dev test lint` and `./dev test for docs/a.md`. Outputs land in `out/summary.md`.

## Always load

- `docs/a.md`: always.

## Load on demand

| If | Load |
| --- | --- |
| b | [the b doc](docs/b.md) |
"""

REGISTRY = """\
budget\t*\t100
budget\tAGENTS.md\t200
set\talways-load\t250\tAGENTS.md,docs/a.md
ephemeral\tdesign/
exempt\t.github/
"""

VALID = {
    "AGENTS.md": AGENTS,
    "README.md": f"# Readme\n\n{OWNS.format(what='the pitch')}\n",
    "docs/a.md": f"# A\n\n{OWNS.format(what='a')}\n\nSee [b](b.md#part) and `scripts/lanes.tsv`.\n",
    "docs/b.md": f"# B\n\n{OWNS.format(what='b')}\n\n```text\n`not/a/path.md`\n```\n",
    "design" + "/draft.md": "no rules here: #" + "12 `missing/file.md`\n",
    ".github/pull_request_template.md": "## Summary\n",
    ".gitignore": "out/\n",
    "scripts/doc-budgets.tsv": REGISTRY,
    "scripts/lanes.tsv": "lint\trequired\t*.py\tdev check lint\n",
}


def fixture(tmp_path: Path, changes: dict[str, str] | None = None) -> Path:
    root = write(tmp_path, {**VALID, **(changes or {})})
    (root / "CLAUDE.md").symlink_to("AGENTS.md")
    return root


def test_a_valid_tree_passes(tmp_path: Path) -> None:
    assert docs.check(fixture(tmp_path), []) == []


def test_a_doc_over_its_budget_fails(tmp_path: Path) -> None:
    text = VALID["docs/b.md"] + "word " * 100
    root = fixture(tmp_path, {"docs/b.md": text})
    assert docs.check(root, []) == [f"docs/b.md: {docs.words(text)} words, over its budget of 100"]


def test_a_set_over_its_budget_fails(tmp_path: Path) -> None:
    total = docs.words(VALID["docs/a.md"]) + docs.words(AGENTS)
    registry = REGISTRY.replace("\t250\t", f"\t{total - 1}\t")
    root = fixture(tmp_path, {"scripts/doc-budgets.tsv": registry})
    assert docs.check(root, []) == [
        f"set always-load: {total} words, over its budget of {total - 1}"
    ]


def test_the_always_load_set_must_match_the_index(tmp_path: Path) -> None:
    registry = REGISTRY.replace("AGENTS.md,docs/a.md", "AGENTS.md,docs/b.md")
    root = fixture(tmp_path, {"scripts/doc-budgets.tsv": registry})
    assert docs.check(root, []) == [
        f"{docs.REGISTRY}: the always-load set must be AGENTS.md plus its Always load list"
    ]


def test_a_budget_row_for_no_doc_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"scripts/doc-budgets.tsv": REGISTRY + "budget\tdocs/gone.md\t10\n"})
    assert docs.check(root, []) == [
        f"{docs.REGISTRY}: budget row for docs/gone.md, which is not a doc"
    ]


def test_a_missing_header_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"docs/b.md": "# B\n\nNo header.\n"})
    assert docs.check(root, []) == [
        "docs/b.md: open with one `> **Owns:** … **Not here:** …` line under the title"
    ]


def test_a_second_header_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"docs/b.md": VALID["docs/b.md"] + OWNS.format(what="more") + "\n"})
    assert docs.check(root, [])[0].startswith("docs/b.md: open with one")


def test_a_doc_missing_from_the_index_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"docs/c.md": f"# C\n\n{OWNS.format(what='c')}\n"})
    assert docs.check(root, []) == ["docs/c.md: not in AGENTS.md's Always load or Load on demand"]


def test_claude_md_must_link_to_agents_md(tmp_path: Path) -> None:
    root = fixture(tmp_path)
    (root / "CLAUDE.md").unlink()
    (root / "CLAUDE.md").write_text("# copy\n", encoding="utf-8")
    assert "CLAUDE.md: must be a symlink to AGENTS.md" in docs.check(root, [])


def test_a_missing_entrypoint_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path)
    (root / "AGENTS.md").unlink()
    assert "AGENTS.md: missing; it is the entrypoint" in docs.check(root, [])


def test_a_broken_link_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"docs/a.md": VALID["docs/a.md"] + "[x](gone.md)\n"})
    assert docs.check(root, []) == ["docs/a.md: link gone.md does not resolve"]


def test_a_cited_path_that_does_not_exist_fails(tmp_path: Path) -> None:
    text = (
        VALID["docs/a.md"] + "Cites `src/gone.py`, `gone.md`, `<x>/a.md`, `a b/c`, `https://x/y`.\n"
    )
    root = fixture(tmp_path, {"docs/a.md": text})
    assert docs.check(root, []) == [
        "docs/a.md: cites src/gone.py, which does not exist",
        "docs/a.md: cites gone.md, which does not exist",
    ]


def test_an_unknown_lane_citation_fails(tmp_path: Path) -> None:
    root = fixture(tmp_path, {"docs/a.md": VALID["docs/a.md"] + "Run `./dev test nope`.\n"})
    assert docs.check(root, []) == [
        "docs/a.md: cites lane nope, which scripts/lanes.tsv does not list"
    ]


@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("Fixed in #" + "42.", "an issue or PR number"),
        ("See https://github.com/o/r/pull/" + "7.", "an issue or PR URL"),
        ("Built by task t" + "668.", "a plan or task ID"),
        ("Drafted in design" + "/draft.md.", "design" + "/draft.md"),
    ],
)
def test_tracker_references_fail(tmp_path: Path, text: str, what: str) -> None:
    root = fixture(tmp_path, {"docs/a.md": VALID["docs/a.md"] + text + "\n"})
    errors = docs.check(root, [])
    assert len(errors) == 1
    assert errors[0].startswith("docs/a.md:")
    assert what in errors[0]


def test_tracker_references_in_code_fail_but_ids_only_in_docs(tmp_path: Path) -> None:
    code = "t" + "1 = 2  # see #" + "9\n"
    root = fixture(tmp_path, {"src/a.py": code, ".github/x.yml": "p" + "123\n"})
    assert sorted(docs.check(root, [])) == [
        ".github/x.yml: names a plan or task ID (p" + "123); docs never cite plans",
        "src/a.py: names an issue or PR number (#" + "9); docs and code never cite the tracker",
    ]


@pytest.mark.parametrize(
    "registry",
    ["budget\tx\tmany\n", "nope\tx\n", "set\tx\t1\n", "budget\tAGENTS.md\t10\n"],
)
def test_a_malformed_registry_fails(tmp_path: Path, registry: str) -> None:
    root = fixture(tmp_path, {"scripts/doc-budgets.tsv": registry})
    assert docs.check(root, [])[0].startswith("doc-budgets.tsv")


def test_a_registry_without_an_always_load_set_fails(tmp_path: Path) -> None:
    registry = "\n".join(line for line in REGISTRY.splitlines() if not line.startswith("set"))
    root = fixture(tmp_path, {"scripts/doc-budgets.tsv": registry + "\n"})
    assert docs.check(root, []) == [f"{docs.REGISTRY}: needs an always-load set"]


def test_hex_colours_and_short_words_are_not_tracker_references(tmp_path: Path) -> None:
    text = VALID["docs/a.md"] + "Tick t1 has p95 latency.\n"
    root = fixture(tmp_path, {"docs/a.md": text, "src/style.py": 'COLOUR = "#333"\n'})
    assert docs.check(root, []) == []
