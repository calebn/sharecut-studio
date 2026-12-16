"""Deliver stage HTTP adapters over ``DeliverService``."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from podcast_mcp.gui.response_schemas import DeliverStatusResponse
from podcast_mcp.gui.routes.deps import resolve_project
from podcast_mcp.gui.routes.project import pin_served_if_allowed
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import DeliverService

router = APIRouter()


@router.get("/api/deliver/status", response_model=DeliverStatusResponse)
def get_deliver_status(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    """Read host Deliver output rows, skip flags, and Next recommendation."""
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    return DeliverService(ProjectWorkspace.open(project_path)).status(role="host").model_dump()
