"""Contract tests for ShareCut Studio video documentation and docs-site wiring."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS_VIDEO = ROOT / "docs" / "video-editing.md"
DOCS_SITE = ROOT / "docs-site"
DOCS_SITE_VIDEO = DOCS_SITE / "pages" / "video.md"
ROUTE_INVENTORY = ROOT / "contracts" / "route-inventory.json"

_VIDEO_ROUTE_RE = re.compile(r"`(/api/video/(?!\*`)[^`\s]+)`")
_VIDEO_ROW_RE = re.compile(
    r"^\|\s*`(GET|HEAD|POST|PUT|PATCH|DELETE)`\s*\|\s*`(/api/video/[^`\s]+)`\s*\|\s*`(host_gate|media_host_gate)`\s*\|",
    re.MULTILINE,
)


# What a browser's own <video> and <img> open, so the token may be in the address.
_MEDIA_HANDLERS = {
    "podcast_mcp.gui.routes.video_proxies:video_asset",
    "podcast_mcp.gui.routes.video_proxies:video_frame",
}


def _expected_video_route_rows() -> set[tuple[str, str, str]]:
    raw = json.loads(ROUTE_INVENTORY.read_text(encoding="utf-8"))
    routes = raw if isinstance(raw, list) else raw.get("routes", [])
    rows: set[tuple[str, str, str]] = set()
    for entry in routes:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path", ""))
        if not path.startswith("/api/video/"):
            continue
        method = str(entry.get("method", ""))
        handler = str(entry.get("handler", ""))
        gate = "media_host_gate" if handler in _MEDIA_HANDLERS else "host_gate"
        rows.add((method, path, gate))
    return rows


def test_video_docs_files_exist() -> None:
    assert DOCS_VIDEO.is_file(), "missing docs/video-editing.md"
    assert DOCS_SITE_VIDEO.is_file(), "missing docs-site/pages/video.md"


def test_docs_site_wires_video_page() -> None:
    index_html = (DOCS_SITE / "index.html").read_text(encoding="utf-8")
    assert 'href="#/video"' in index_html
    assert 'data-nav="video"' in index_html

    site_js = (DOCS_SITE / "assets" / "site.js").read_text(encoding="utf-8")
    assert 'file: "video.md"' in site_js
    assert 'nav: "video"' in site_js
    assert "|video" in site_js or "video|" in site_js

    readme = (DOCS_SITE / "README.md").read_text(encoding="utf-8")
    assert "pages/video.md" in readme

    llms = (DOCS_SITE / "llms.txt").read_text(encoding="utf-8")
    assert "#/video" in llms
    assert "pages/video.md" in llms

    home = (DOCS_SITE / "pages" / "home.md").read_text(encoding="utf-8")
    assert "#/video" in home


def test_video_docs_cover_exact_route_inventory() -> None:
    expected_rows = _expected_video_route_rows()
    assert len(expected_rows) == 50, "route-inventory.json /api/video/* route count changed"
    expected_paths = {path for _, path, _ in expected_rows}
    for path in (DOCS_SITE_VIDEO, DOCS_VIDEO):
        text = path.read_text(encoding="utf-8")
        documented_rows = set(_VIDEO_ROW_RE.findall(text))
        assert documented_rows == expected_rows, (
            f"{path.relative_to(ROOT)} video route rows mismatch route-inventory.json: "
            f"extra={sorted(documented_rows - expected_rows)} "
            f"missing={sorted(expected_rows - documented_rows)}"
        )
        documented_paths = set(_VIDEO_ROUTE_RE.findall(text))
        assert documented_paths == expected_paths, (
            f"{path.relative_to(ROOT)} prose /api/video/* paths mismatch route-inventory.json: "
            f"extra={sorted(documented_paths - expected_paths)} "
            f"missing={sorted(expected_paths - documented_paths)}"
        )


def test_video_docs_state_gate_and_browser_matrix() -> None:
    for path in (DOCS_SITE_VIDEO, DOCS_VIDEO):
        text = path.read_text(encoding="utf-8")
        assert "PODCAST_VIDEO" in text
        assert "media_host_gate" in text
        assert "host_gate" in text
        assert "Chromium" in text
        assert "WebKit" in text
        assert "Firefox" in text
        assert "untested" in text.lower()
