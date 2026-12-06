"""Read-only DAW-style web viewer for episode projects."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from podcast_mcp.gui.assembler import build_project_view, dump_project_projection
from podcast_mcp.gui.pending_mapper import map_pending_edits_to_timeline

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = [
    "build_project_view",
    "create_app",
    "dump_project_projection",
    "map_pending_edits_to_timeline",
]


def create_app(*args: Any, **kwargs: Any) -> FastAPI:
    from podcast_mcp.gui.server import create_app as _create_app

    return _create_app(*args, **kwargs)
