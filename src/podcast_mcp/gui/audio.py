"""GUI audio helpers - thin adapters over :class:`~podcast_mcp.services.document.play.PlayService`.

Path resolution for premix / processed stems / raw media lives in PlayService so
CLI, MCP, and the DAW viewer stay on one code path.
"""

from __future__ import annotations

from collections.abc import Callable
from os import stat_result
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from starlette.background import BackgroundTask

from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PendingPreviewSpan, PlayService, TransportPath
from podcast_mcp.util.workspace_admission import WorkspaceRef, retain_operation


def resolve_viewer_audio(
    workspace: ProjectWorkspace,
    *,
    kind: str,
    track_id: str | None = None,
    source_id: str | None = None,
    rerender: bool = False,
    build_stem: bool = False,
) -> Path:
    """Return a WAV path for browser playback via :meth:`PlayService.resolve_transport_path`."""
    return resolve_viewer_transport(
        workspace,
        kind=kind,
        track_id=track_id,
        source_id=source_id,
        rerender=rerender,
        build_stem=build_stem,
    ).path


def resolve_viewer_transport(
    workspace: ProjectWorkspace,
    *,
    kind: str,
    track_id: str | None = None,
    source_id: str | None = None,
    rerender: bool = False,
    build_stem: bool = False,
) -> TransportPath:
    """Same as :func:`resolve_viewer_audio` but returns the full transport metadata."""
    return PlayService(workspace).resolve_transport_path(
        kind,
        track_id=track_id,
        source_id=source_id,
        rerender=rerender,
        build_stem=build_stem,
    )


# Cross-origin pages (guest and relay) may read these; the CORS middleware exposes them.
PENDING_PREVIEW_HEADER_NAMES = (
    "X-Preview-Edit-Id",
    "X-Preview-Mode",
    "X-Preview-Pad-Sec",
    "X-Preview-Start-Sec",
    "X-Preview-End-Sec",
    "X-Preview-Edit-Start-Sec",
    "X-Preview-Edit-End-Sec",
    "X-Preview-Suggested-At-Sec",
    "X-Preview-Shift-Sec",
)


def pending_preview_headers(span: PendingPreviewSpan) -> dict[str, str]:
    """Where a pending-preview file sits (seconds), so the page can place A / B playheads.

    ``Start`` / ``End`` bound the file on its own timeline; ``Edit-Start`` / ``Edit-End``
    are the edit on the current timeline. The Suggested side starts ``Suggested-At`` into
    the file and plays what follows the edit ``Shift`` later than now (less than 0: earlier).
    """
    return {
        "X-Preview-Edit-Id": span.edit_id,
        "X-Preview-Mode": span.mode,
        "X-Preview-Pad-Sec": f"{span.pad_sec:.3f}",
        "X-Preview-Start-Sec": f"{span.start_sec:.3f}",
        "X-Preview-End-Sec": f"{span.end_sec:.3f}",
        "X-Preview-Edit-Start-Sec": f"{span.edit_start_sec:.3f}",
        "X-Preview-Edit-End-Sec": f"{span.edit_end_sec:.3f}",
        "X-Preview-Suggested-At-Sec": f"{span.suggested_at_sec:.3f}",
        "X-Preview-Shift-Sec": f"{span.shift_sec:.3f}",
    }


def audio_cache_headers(st: stat_result) -> dict[str, str]:
    """Cache metadata for the descriptor pinned by the response."""
    return {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=0, must-revalidate",
        "ETag": f'"{st.st_mtime_ns}-{st.st_size}"',
    }


def pinned_audio_response(
    path: Path,
    *,
    request: Request | None = None,
    cache: bool = True,
    workspace: WorkspaceRef | None = None,
    on_release: Callable[[], None] | None = None,
    **kwargs: Any,
) -> PinnedFileResponse | Response:
    """Pin *path* for streaming, with cache headers and an ``If-None-Match`` 304 when *cache*.

    *on_release* runs once streaming ends. When nothing will stream (the pin fails, a 304 is
    returned, or header setup raises), the descriptor is closed and *on_release* runs here.
    The workspace admission, when supplied, also lasts until that descriptor is closed.
    """
    release_workspace: Callable[[], None] | None = None

    def release() -> None:
        try:
            if release_workspace is not None:
                release_workspace()
        finally:
            if on_release is not None:
                on_release()

    try:
        if workspace is not None:
            release_workspace = retain_operation(workspace)
        response = PinnedFileResponse(
            path,
            background=BackgroundTask(release) if workspace or on_release else None,
            **kwargs,
        )
    except BaseException:
        release()
        raise
    not_modified: dict[str, str] | None = None
    try:
        if cache:
            st = response.stat_result
            assert st is not None  # PinnedFileResponse always passes the pinned fstat
            headers = audio_cache_headers(st)
            inm = request.headers.get("if-none-match") if request is not None else None
            if inm is not None and headers["ETag"] in inm:
                not_modified = headers
            else:
                response.headers.update(headers)
    except BaseException:
        response.close()
        release()
        raise
    if not_modified is not None:
        response.close()
        release()
        return Response(status_code=304, headers=not_modified)
    return response


def audio_file_response(
    path: Path,
    *,
    filename: str | None = None,
    request: Request | None = None,
    workspace: WorkspaceRef | None = None,
) -> PinnedFileResponse | Response:
    """Stream a WAV with Range + ETag so waveform byte ranges can be cached."""
    return pinned_audio_response(
        path,
        request=request,
        workspace=workspace,
        media_type="audio/wav",
        filename=filename or path.name,
        content_disposition_type="inline",
    )
