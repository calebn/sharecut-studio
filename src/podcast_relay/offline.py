"""Load standalone relay offline HTML from static CSS/HTML files."""

from __future__ import annotations

import html
from functools import lru_cache
from pathlib import Path

_STATIC = Path(__file__).resolve().parent / "static"

OFFLINE_RECORD_SCRIPT_PATH = "/api/relay/offline-record.js"


@lru_cache(maxsize=8)
def _static_text(name: str) -> str:
    return (_STATIC / name).read_text(encoding="utf-8")


def offline_record_script() -> str:
    """Return the origin-scoped cold-start OPFS recovery script for offline `/rec/` pages."""
    # The offline page must not need a second request or load remote code.
    return "\n".join(
        ("(() => {", _static_text("offline-sha256.js"), _static_text("offline-record.js"), "})();")
    )


def offline_page(
    *,
    title: str,
    heading: str,
    body_html: str,
    script_src: str | None = None,
) -> str:
    """Fill the offline template. *body_html* is trusted markup (``<p>`` / ``<code>``)."""
    css = _static_text("brand-tokens.css") + "\n" + _static_text("offline.css")
    script_tag = (
        f'<script src="{html.escape(script_src, quote=True)}" defer></script>' if script_src else ""
    )
    return (
        _static_text("offline.html")
        .replace("__TITLE__", html.escape(title), 1)
        .replace("__CSS__", css, 1)
        .replace("__HEADING__", html.escape(heading), 1)
        .replace("__BODY__", body_html, 1)
        .replace("__SCRIPT__", script_tag, 1)
    )
