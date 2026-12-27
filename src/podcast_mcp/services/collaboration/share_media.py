"""Share-scoped media upload and staged-batch cancel helpers (Editor links)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from podcast_mcp.util.workspace_admission import operation, project_ref

if TYPE_CHECKING:
    from podcast_mcp.services.media import (
        UploadChunkDone,
        UploadChunkPending,
        UploadChunkStaged,
    )


def share_upload_media(
    token: str,
    *,
    filename: str,
    data: bytes,
    upload_id: str | None = None,
    chunk_index: int = 0,
    total_chunks: int = 1,
    stage_only: bool = False,
    batch_id: str | None = None,
) -> UploadChunkDone | UploadChunkStaged | UploadChunkPending:
    """Chunked upload into host ``raw/`` or staging (requires ``edit``)."""
    from podcast_mcp.services.collaboration.share_access import require_share_edit
    from podcast_mcp.services.media import reserved_raw_paths, write_upload_chunk

    _row, ws = require_share_edit(token)
    with operation(project_ref(ws.project)):
        return write_upload_chunk(
            ws.project.workspace_path(),
            filename=filename,
            data=data,
            upload_id=upload_id,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
            reserved=reserved_raw_paths(ws.project),
            stage_only=stage_only,
            batch_id=batch_id,
        )


def share_cancel_staged_media(token: str, *, batch_id: str) -> bool:
    """Cancel an uncommitted media import batch (requires ``edit``)."""
    from podcast_mcp.services.collaboration.share_access import require_share_edit
    from podcast_mcp.services.media import cancel_staged_batch

    _row, ws = require_share_edit(token)
    with operation(project_ref(ws.project)):
        return cancel_staged_batch(ws.project.workspace_path(), batch_id)
