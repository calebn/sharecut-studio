"""Host proxy manifest and chunk routes for the signed-rate transport (#5713, part of #3234).

The guest reads the same chunks through ``/api/review/{token}/daw/proxy/...``; the host reads
them here by project path. Chunks are content-addressed by their hash, so a browser may keep
them; a hash the project no longer accepts is refused with ``proxy_generation_unavailable``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.response_schemas_review import HostProxyManifestResponse
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    host_gate,
    media_host_gate,
    resolve_project,
)
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    accepted_proxy_chunk_path,
    ensure_proxy_manifest,
    proxy_manifest_payload,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_admission import operation, project_ref

router = APIRouter()

# The URL names the chunk's bytes, so a cached copy never goes stale.
_IMMUTABLE = "private, max-age=31536000, immutable"
_REFUSED = (KeyError, FileNotFoundError, ValueError, CodedError, ProjectMergeConflict)


def _proxy_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ProjectMergeConflict):
        return coded_exception_error(409, exc, code="project_merge_conflict")
    if getattr(exc, "code", None) == "proxy_generation_unavailable":
        return coded_exception_error(409, exc, code="proxy_generation_unavailable")
    if isinstance(exc, (KeyError, FileNotFoundError)):
        return coded_exception_error(404, exc, code="proxy_not_found")
    return coded_exception_error(400, exc, code="proxy_unavailable")


@router.get(
    "/api/proxy/manifest",
    dependencies=[Depends(host_gate)],
    response_model=HostProxyManifestResponse,
)
def get_proxy_manifest(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    mode: str = Query("edited", pattern="^edited$", description="edited: the FX stems"),
) -> Mapping[str, Any]:
    """Per-track proxy chunks for the host transport, built or reused like the share's."""
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    query = urlencode({"path": str(project_path)})

    def chunk_url(track_id: str, proxy_hash: str, index: int) -> str:
        return f"/api/proxy/{track_id}/{proxy_hash}/{index}?{query}"

    with operation(project_ref(ws.project)):
        try:
            generation = ensure_proxy_manifest(ws)
        except _REFUSED as exc:
            raise _proxy_error(exc) from exc
    return proxy_manifest_payload(generation, chunk_url)


@router.get(
    "/api/proxy/{track_id}/{proxy_hash}/{chunk_idx}", dependencies=[Depends(media_host_gate)]
)
def get_proxy_chunk(
    request: Request,
    track_id: str,
    proxy_hash: str,
    chunk_idx: int,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> Response:
    """One MP3 chunk of an accepted proxy generation (supports HTTP Range)."""
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    with operation(project_ref(ws.project)) as workspace:
        try:
            chunk = accepted_proxy_chunk_path(ws, track_id, chunk_idx, expected_hash=proxy_hash)
            response = pinned_audio_response(
                chunk,
                request=request,
                workspace=workspace,
                media_type="audio/mpeg",
                filename=chunk.name,
                content_disposition_type="inline",
            )
        except _REFUSED as exc:
            raise _proxy_error(exc) from exc
    response.headers["Cache-Control"] = _IMMUTABLE
    return response
