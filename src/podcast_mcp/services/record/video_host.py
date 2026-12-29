"""The host's own camera video for the host's page: who may record, and what became of it (#6042)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import DISK_RESERVE_BYTES, free_disk_bytes
from podcast_mcp.services.record.sessions import load_session_recovery_state
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordSnapshot,
    find_participant,
)
from podcast_mcp.services.record.take_wall import take_sec
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.record.video_host_files import HostVideoFiles
from podcast_mcp.services.record.video_landing_authority import segment_agreed
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PARTICIPANT_SESSION_BYTES,
    VIDEO_SEGMENT_MAX_BYTES,
    VideoQuotaExceededError,
    VideoUploadGoneError,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError
from podcast_mcp.util.workspace_admission import operation, project_ref

_S = VideoSegmentState
_WAITING = frozenset({_S.OPEN, _S.COMPLETING, _S.UPLOADED, _S.STAGED})
_FAILED = frozenset({_S.FAILED, _S.LAND_FAILED, _S.EXPIRED})


@dataclass(frozen=True)
class HostVideoStatus:
    """How many segments of the host's video in a session stand where.

    ``takes`` are those that have some of it. No segment is opened or grown while less than
    ``reserve_bytes`` of the disk's ``free_bytes`` would be left.
    """

    waiting: int
    on_timeline: int
    failed: int
    takes: list[int]
    free_bytes: int
    reserve_bytes: int


def _session(ws: ProjectWorkspace, session_id: str) -> RecordSnapshot:
    held = load_session_recovery_state(ws.project, session_id)
    if held is None:
        raise CodedKeyError("record session not found", code="record_session_not_found")
    return held[0]


def _ledger(ws: ProjectWorkspace) -> VideoSegmentStore:
    return cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )


def _refuse_discarded(project: EpisodeProject, session_id: str, take_index: int) -> None:
    if take_index in RecordUploadService(project).tombstoned_takes(session_id):
        raise RecordUploadError("the take was discarded", code="take_discarded")


def open_host_video(
    ws: ProjectWorkspace, session_id: str, take_index: int, *, start_sec: float, rung_id: str
) -> int:
    """Start a segment of the host's camera and give its number."""
    snap = _session(ws, session_id)
    _refuse_discarded(ws.project, session_id, take_index)
    host = find_participant(snap, HOST_PARTICIPANT_ID)
    take = next((item for item in snap.takes if item.take_index == take_index), None)
    if (
        host is None
        or take is None
        or not segment_agreed(snap, host, take, take_sec(take, start_sec), None, reserved_ns=None)
    ):
        raise CodedPermissionError("the host is not being recorded", code="record_consent_required")
    ledger = _ledger(ws)
    files = HostVideoFiles(ws.project.workspace_path())
    used = ledger.usage(session_id, HOST_PARTICIPANT_ID).participant_live_bytes + sum(
        segment.path.stat().st_size for segment in files.segments(session_id)
    )
    if used + VIDEO_SEGMENT_MAX_BYTES > VIDEO_PARTICIPANT_SESSION_BYTES:
        raise VideoQuotaExceededError("video upload quota exceeded", limit="session")
    rows = ledger.rows_for_participant(session_id, HOST_PARTICIPANT_ID)
    taken = [row.segment_index for row in rows if row.take_index == take_index]
    with operation(project_ref(ws.project)):
        return files.open(
            session_id, take_index, start_sec=start_sec, rung_id=rung_id, taken=taken
        ).segment_index


def grow_host_video(
    project_file: Path,
    session_id: str,
    take_index: int,
    segment_index: int,
    *,
    offset: int,
    data: bytes,
) -> int:
    """Add to a segment and give its size. The project isn't read for each fragment of a take."""
    workspace = project_file.parent
    with operation(workspace):
        try:
            return HostVideoFiles(workspace).append(
                session_id, take_index, segment_index, offset=offset, data=data
            )
        except VideoUploadGoneError:
            project = ProjectWorkspace.open(project_file).project
            _refuse_discarded(project, session_id, take_index)
            raise


def host_video_status(ws: ProjectWorkspace, session_id: str) -> HostVideoStatus:
    _session(ws, session_id)
    workspace = ws.project.workspace_path()
    gone = RecordUploadService(ws.project).tombstoned_takes(session_id)
    files = [s for s in HostVideoFiles(workspace).segments(session_id) if s.take_index not in gone]
    rows = _ledger(ws).rows_for_participant(session_id, HOST_PARTICIPANT_ID)
    used = {source.path for source in ws.project.sources}
    standing = [
        row
        for row in rows
        if row.take_index not in gone and row.reason != VideoSegmentReason.DELETED_BY_HOST.value
    ]
    states = [row.state for row in standing]
    return HostVideoStatus(
        waiting=len(files) + sum(state in _WAITING for state in states),
        on_timeline=sum(row.state is _S.LANDED and row.relpath in used for row in standing),
        failed=sum(state in _FAILED for state in states),
        takes=sorted({s.take_index for s in files} | {row.take_index for row in rows} - gone),
        free_bytes=free_disk_bytes(workspace),
        reserve_bytes=DISK_RESERVE_BYTES,
    )


__all__ = ["HostVideoStatus", "grow_host_video", "host_video_status", "open_host_video"]
