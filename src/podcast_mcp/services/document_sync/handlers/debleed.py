"""Document-plane acoustic de-bleed: applies a prepared plan in the service's own history step."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.util.project_state import REQUEST_RENDER_LOCK_TIMEOUT_SEC


def debleed_tracks(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return dict(
        AnalysisService(ws).apply_debleed_tracks(
            force=p["force"], lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC
        )
    )


def set_track_debleed(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return dict(
        AnalysisService(ws).apply_set_track_debleed(
            track_id=p["track_id"],
            enabled=p["enabled"],
            lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC,
        )
    )
