"""Every relative link and heading anchor in tracked Markdown resolves."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
links = load_script("check_doc_links", register=True)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    return tmp_path


def _targets(root: Path) -> list[str]:
    return [problem.target for problem in links.check(root)]


def test_a_broken_file_link_is_reported_with_its_line(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "README.md": "ok [a](docs/a.md)\n\n![i](missing.png)\n[b](docs/b.md)\n[r]: gone.md\n",
            "docs/a.md": '[up](../README.md "title") <img src="nope.svg">\n',
        },
    )

    assert [(p.doc, p.line, p.target) for p in links.check(root)] == [
        ("README.md", 3, "missing.png"),
        ("README.md", 4, "docs/b.md"),
        ("README.md", 5, "gone.md"),
        ("docs/a.md", 1, "nope.svg"),
    ]


def test_a_broken_anchor_is_reported(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "a.md": (
                "# Top `code` (x)\n## Twice\n## Twice\n```\n## Fenced\n```\n"
                '<a id="manual"></a>\n\n'
                "[1](#top-code-x) [2](#twice-1) [3](#manual) [4](b.md#there)\n"
                "[5](#fenced) [6](#twice-2) [7](b.md#gone)\n"
            ),
            "b.md": "## There\n",
        },
    )

    assert _targets(root) == ["#fenced", "#twice-2", "b.md#gone"]


def test_code_comments_urls_and_excluded_files_are_skipped(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "a.md": (
                "```md\n[x](no.md)\n```\n~~~~\n```\n[x](no.md)\n~~~~\n"
                "`[x](no.md)` ``a ` [x](no.md)`` `wrapped\n[x](no.md)`\n"
                "<!-- [x](no.md) -->\n"
                "[u](https://example.com/no.md) [m](mailto:a@example.com) [p](//host/x)\n"
                "[`code`](b.md) [s](b%20c.md) [n](script.py#L3)\n"
            ),
            "b.md": "",
            "b c.md": "",
            "script.py": "",
            "CHANGELOG.md": "[x](no.md)\n",
            ".impeccable/n.md": "[x](no.md)\n",
            ".agents/skills/impeccable/SKILL.md": "[x](no.md)\n",
        },
    )

    assert _targets(root) == []


def test_site_routes_must_be_in_the_sites_route_table(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "ux/assets/site.js": 'const ROUTES = {\n  "": { file: "home.md" },\n'
            '  "two-words": {\n    file: "home.md",\n  },\n};\n',
            "ux/pages/home.md": "[h](#/) [t](#/two-words) [s](#/screens/one) [x](#/nope)\n",
            "ux/pages/screens/one.md": "[y](#/screens/two)\n",
        },
    )

    assert _targets(root) == ["#/nope", "#/screens/two"]


def test_the_repository_has_no_broken_links() -> None:
    assert [str(problem) for problem in links.check(ROOT)] == []
