"""Static /assets with long-cache headers for Vite hashed filenames."""

from __future__ import annotations

import html
from pathlib import Path

from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from podcast_mcp.services.app import missing_bundle_message


def missing_bundle_response(root: Path) -> HTMLResponse:
    """Short page for ``GET /`` explaining the same thing; the API stays up."""
    message = html.escape(missing_bundle_message(root)).replace("`", "")
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<title>ShareCut Studio web build missing</title></head><body>"
        "<h1>ShareCut Studio web build missing</h1>"
        f"<p>{message}</p>"
        "<p>The API and host MCP endpoint are running; only the browser UI is unavailable.</p>"
        "</body></html>"
    )
    return HTMLResponse(body, status_code=503, headers={"Cache-Control": "no-store"})


class ImmutableAssetsStaticFiles(StaticFiles):
    """Serve hashed build assets with immutable Cache-Control."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
