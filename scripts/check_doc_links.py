#!/usr/bin/env python3
"""Check the relative links and heading anchors in every tracked Markdown file.

Usage:
  python3 scripts/check_doc_links.py  # exit 1 and list each broken link

Links resolve from the file that holds them, as GitHub renders them. A ``#/name``
link in ux/pages or docs-site/pages must be a route in that site's assets/site.js.
External URLs and code are skipped. Stdlib only, like docs_sync.py.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import unquote

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from scripts.decisions_index import slugify

# Release notes are generated, and impeccable is vendored from upstream.
EXCLUDED = ("CHANGELOG.md", ".agents/skills/impeccable/", ".impeccable/")
SITES = ("ux", "docs-site")

_FENCE_RE = re.compile(r"^[ \t>]*(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", re.M)
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.S)
_COMMENT_RE = re.compile(r"(?<!`)<!--.*?-->", re.S)
_HTML_ID_RE = re.compile(r"""<a\s[^>]*?(?:id|name)=["']([^"']+)["']""")
_INLINE_LINK_RE = re.compile(r"\]\(\s*(<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))+)")
_REFERENCE_DEF_RE = re.compile(r"^ {0,3}\[[^\]^\n]+\]:[ \t]*(<[^<>\n]*>|\S+)", re.M)
_HTML_LINK_RE = re.compile(r"""<(?:a|img|source)\s[^>]*?(?:href|src)=["']([^"']*)["']""")
_EXTERNAL_RE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
_ROUTE_RE = re.compile(r'^\s*"?([\w-]*)"?:\s*\{\s*file:', re.M)


@dataclass(frozen=True)
class Problem:
    doc: str
    line: int
    target: str
    reason: str

    def __str__(self) -> str:
        return f"{self.doc}:{self.line}: {self.target}: {self.reason}"


def _blank(match: re.Match[str]) -> str:
    """The match with its text removed and its newlines kept, so line numbers hold."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _without_fences(text: str) -> str:
    lines: list[str] = []
    fence = ""
    for line in text.split("\n"):
        match = _FENCE_RE.match(line)
        if not fence and match:
            fence = match.group(1)
            line = ""
        elif fence:
            if match and match.group(1).startswith(fence) and not match.group(2).strip():
                fence = ""
            line = ""
        lines.append(line)
    return "\n".join(lines)


@cache
def anchors(path: Path) -> frozenset[str]:
    """The heading slugs GitHub gives *path*, plus its explicit ``<a id>`` anchors."""
    text = _COMMENT_RE.sub(_blank, _without_fences(path.read_text(encoding="utf-8")))
    found = set(_HTML_ID_RE.findall(text))
    counts: dict[str, int] = {}
    for heading in _HEADING_RE.findall(text):
        slug = slugify(heading)
        seen = counts.get(slug, 0)
        counts[slug] = seen + 1
        found.add(f"{slug}-{seen}" if seen else slug)
    return frozenset(found)


def targets(text: str) -> Iterator[tuple[int, str]]:
    """``(line, target)`` for every link outside code and comments, in line order."""
    text = _CODE_SPAN_RE.sub(_blank, _without_fences(text))
    text = _COMMENT_RE.sub(_blank, text)
    found = [
        (match.start(1), match.group(1).strip("<>"))
        for pattern in (_INLINE_LINK_RE, _REFERENCE_DEF_RE, _HTML_LINK_RE)
        for match in pattern.finditer(text)
    ]
    for start, target in sorted(found):
        yield text.count("\n", 0, start) + 1, target


def _route_reason(root: Path, doc: str, route: str) -> str | None:
    site = doc.split("/", 1)[0]
    pages = root / site / "pages"
    screen = re.fullmatch(r"screens/([\w-]+)", route)
    if screen:
        found = (pages / "screens" / f"{screen.group(1)}.md").is_file()
    else:
        script = (root / site / "assets/site.js").read_text(encoding="utf-8")
        found = route.rstrip("/") in _ROUTE_RE.findall(script)
    return None if found else f"no such route on the {site} site"


def broken_reason(root: Path, doc: str, target: str) -> str | None:
    """Why *target*, written in *doc*, does not resolve, or None when it does."""
    if not target or _EXTERNAL_RE.match(target):
        return None
    if target.startswith("#/") and doc.startswith(tuple(f"{site}/pages/" for site in SITES)):
        return _route_reason(root, doc, target[2:])
    path_text, _, anchor = target.partition("#")
    path_text = unquote(path_text.partition("?")[0])
    path = root / doc
    if path_text:
        base = root if path_text.startswith("/") else path.parent
        path = (base / path_text.lstrip("/")).resolve()
        if not path.is_relative_to(root) or not path.exists():
            return "no such file"
    if anchor and path.suffix == ".md" and unquote(anchor) not in anchors(path):
        return "no such heading"
    return None


def tracked_markdown(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md", "*.mdc"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [name for name in out.split("\0") if name and not name.startswith(EXCLUDED)]


def check(root: Path) -> list[Problem]:
    root = root.resolve()
    anchors.cache_clear()
    problems: list[Problem] = []
    for doc in tracked_markdown(root):
        path = root / doc
        if path.is_symlink() or not path.is_file():
            continue
        for line, target in targets(path.read_text(encoding="utf-8")):
            reason = broken_reason(root, doc, target)
            if reason:
                problems.append(Problem(doc, line, target, reason))
    return problems


def main() -> int:
    root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True
        ).stdout.strip()
    )
    problems = check(root)
    for problem in problems:
        print(f"doc-links: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
