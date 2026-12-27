"""The host's own camera video for the host's page: who may record, and what became of it (#6042)."""

from __future__ import annotations

from dataclasses import dataclass

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import free_disk_bytes
from podcast_mcp.services.record.sessions import load_session_recovery_state
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordSnapshot,
    find_participant,
)
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.record.video_host_files import HostVideoFiles
from podcast_mcp.services.record.video_landing_authority import segment_agreed
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PARTICIPANT_SESSION_BYTES,
    VIDEO_SEGMENT_MAX_BYTES,
    VideoQuotaExceededError,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError
from podcast_mcp.util.workspace_admission import operation, project_ref

_S = VideoSegmentState
_WAITING = frozenset({_S.OPEN, _S.COMPLETING, _S.UPLOADED, _S.STAGED})
_FAILED = frozenset({_S.FAILED, _S.LAND_FAILED, _S.EXPIRED})


@dataclass(frozen=True)
class HostVideoStatus:
    """How many segments of the host's video in a session stand where."""

    waiting: int
    on_timeline: int
    failed: int
    free_bytes: int


def _session(ws: ProjectWorkspace, session_id: str) -> RecordSnapshot:
    held = load_session_recovery_state(ws.project, session_id)
    if held is None:
        raise CodedKeyError("record session not found", code="record_session_not_found")
    return held[0]


def _ledger(ws: ProjectWorkspace) -> VideoSegmentStore:
    return cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )


def open_host_video(
    ws: ProjectWorkspace, session_id: str, take_index: int, *, start_sec: float, rung_id: str
) -> int:
    """Start a segment of the host's camera and give its number."""
    snap = _session(ws, session_id)
    if take_index in RecordUploadService(ws.project).tombstoned_takes(session_id):
        raise RecordUploadError("the take was discarded", code="take_discarded")
    host = find_participant(snap, HOST_PARTICIPANT_ID)
    take = next((item for item in snap.takes if item.take_index == take_index), None)
    if (
        host is None
        or take is None
        or not segment_agreed(snap, host, take, start_sec, None, reserved_ns=None)
    ):
        raise CodedPermissionError("the host is not being recorded", code="record_consent_required")
    ledger = _ledger(ws)
    files = HostVideoFiles(ws.project.workspace_path())
    used = ledger.usage(session_id, HOST_PARTICIPANT_ID).participant_live_bytes + sum(
        segment.path.stat().st_size for segment in files.segments(session_id)
    )
    if used + VIDEO_SEGMENT_MAX_BYTES > VIDEO_PARTICIPANT_SESSION_BYTES:
        raise VideoQuotaExceededError("video upload quota exceeded")
    rows = ledger.rows_for_participant(session_id, HOST_PARTICIPANT_ID)
    after = max((row.segment_index for row in rows if row.take_index == take_index), default=-1)
    with operation(project_ref(ws.project)):
        return files.open(
            session_id, take_index, start_sec=start_sec, rung_id=rung_id, after=after
        ).segment_index


def host_video_status(ws: ProjectWorkspace, session_id: str) -> HostVideoStatus:
    _session(ws, session_id)
    workspace = ws.project.workspace_path()
    gone = RecordUploadService(ws.project).tombstoned_takes(session_id)
    files = HostVideoFiles(workspace).segments(session_id)
    states = [
        row.state for row in _ledger(ws).rows_for_participant(session_id, HOST_PARTICIPANT_ID)
    ]
    return HostVideoStatus(
        waiting=sum(segment.take_index not in gone for segment in files)
        + sum(state in _WAITING for state in states),
        on_timeline=states.count(_S.LANDED),
        failed=sum(state in _FAILED for state in states),
        free_bytes=free_disk_bytes(workspace),
    )


__all__ = ["HostVideoStatus", "host_video_status", "open_host_video"]
