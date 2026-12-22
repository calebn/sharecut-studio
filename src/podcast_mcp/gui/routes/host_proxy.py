"""Host proxy manifest and chunk routes for the signed-rate transport (#5713, part of #3234).

The guest reads the same Edited chunks through ``/api/review/{token}/daw/proxy/...``; the host
reads them here by project path. ``mode=original`` serves the raw recordings instead (no chain,
gate or restore; the same clips), from ``/api/proxy/original/...``. Chunks are content-addressed
by their hash, so a browser may keep them; a hash the project no longer accepts is refused with
``proxy_generation_unavailable``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal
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
    original_proxy_chunk_path,
    original_proxy_manifest,
    proxy_manifest_payload,
    restore_freed,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_admission import operation, project_ref

router = APIRouter()

# A content hash (64 hex) names the chunk's bytes, so a cached copy never goes stale. A
# 16-hex bootstrap hash fingerprints the inputs only and keeps the default revalidation.
_IMMUTABLE = "private, max-age=31536000, immutable"
_CONTENT_HASH = re.compile(r"[0-9a-f]{64}")
# The proxy pipeline's own refusals. Any other coded error (unreadable project, stale
# workspace, newer format, missing model) goes to the app's handlers unchanged.
_STATUS = {
    "proxy_not_found": 404,
    # 404, as the guest route answers it: the client reads the code and refetches.
    "proxy_generation_unavailable": 404,
    "track_not_found": 404,
    "clip_not_found": 404,
    "proxy_inputs_changed": 409,
    "bleed_restore_inputs_changed": 409,
    "proxy_artifact_damaged": 409,
    "clip_source_missing": 400,
    "track_has_no_media": 400,
    "invalid_arguments": 400,
    "source_released": 404,
}


def _refused(exc: CodedError) -> HTTPException | None:
    status = _STATUS.get(exc.code)
    return None if status is None else coded_exception_error(status, exc, code=exc.code)


@router.get(
    "/api/proxy/manifest",
    dependencies=[Depends(host_gate)],
    response_model=HostProxyManifestResponse,
)
def get_proxy_manifest(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    mode: Literal["edited", "original"] = Query(
        "edited", description="edited: the FX stems; original: the raw recordings, same clips"
    ),
    restore: bool = Query(
        False, description="The person asked to play: fetch freed originals back first"
    ),
) -> Mapping[str, Any]:
    """Per-track proxy chunks for the host transport, built or reused like the share's."""
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    query = urlencode({"path": str(project_path)})
    if restore:
        restore_freed(ws, wait=False)

    def chunk_url(track_id: str, proxy_hash: str, index: int) -> str:
        return f"/api/proxy/{track_id}/{proxy_hash}/{index}?{query}"

    def original_chunk_url(track_id: str, proxy_hash: str, index: int) -> str:
        return f"/api/proxy/original/{track_id}/{proxy_hash}/{index}?{query}"

    with operation(project_ref(ws.project)):
        try:
            if mode == "original":
                return original_proxy_manifest(ws, original_chunk_url)
            generation = ensure_proxy_manifest(ws)
        except ProjectMergeConflict as exc:
            raise coded_exception_error(409, exc, code="project_merge_conflict") from exc
        except CodedError as exc:
            if (refusal := _refused(exc)) is None:
                raise
            raise refusal from exc
    return {**proxy_manifest_payload(generation, chunk_url), "mode": "edited"}


def _chunk_response(
    request: Request, path: str, proxy_hash: str, find: Callable[[ProjectWorkspace], Path]
) -> Response:
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    with operation(project_ref(ws.project)) as workspace:
        try:
            chunk = find(ws)
            response = pinned_audio_response(
                chunk,
                request=request,
                workspace=workspace,
                media_type="audio/mpeg",
                filename=chunk.name,
                content_disposition_type="inline",
            )
        except CodedError as exc:
            if (refusal := _refused(exc)) is None:
                raise
            raise refusal from exc
    if _CONTENT_HASH.fullmatch(proxy_hash):
        response.headers["Cache-Control"] = _IMMUTABLE
    return response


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
    return _chunk_response(
        request,
        path,
        proxy_hash,
        lambda ws: accepted_proxy_chunk_path(ws, track_id, chunk_idx, expected_hash=proxy_hash),
    )


@router.get(
    "/api/proxy/original/{track_id}/{proxy_hash}/{chunk_idx}",
    dependencies=[Depends(media_host_gate)],
)
def get_original_proxy_chunk(
    request: Request,
    track_id: str,
    proxy_hash: str,
    chunk_idx: int,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> Response:
    """One MP3 chunk of a recording's current Original proxy (supports HTTP Range)."""
    return _chunk_response(
        request,
        path,
        proxy_hash,
        lambda ws: original_proxy_chunk_path(ws, track_id, proxy_hash, chunk_idx),
    )
