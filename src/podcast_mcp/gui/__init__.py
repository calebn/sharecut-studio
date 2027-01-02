"""Read-only DAW-style web viewer for episode projects."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["create_app"]


def create_app(*args: Any, **kwargs: Any) -> FastAPI:
    from podcast_mcp.gui.server import create_app as _create_app

    return _create_app(*args, **kwargs)
