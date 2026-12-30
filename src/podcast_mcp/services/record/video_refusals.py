"""Keep why presign refused a guest's camera video, so the host can be told.

Noting one never changes what the guest is answered.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol, TypeVar

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import RecordSnapshot
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.services.record.video_guest_upload import GuestVideoTarget
from podcast_mcp.services.record.video_segment_states import VideoRefusal
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    VideoAttemptsExceededError,
    VideoDiskFullError,
    VideoGapError,
    VideoObjectRejectedError,
    VideoPartsMissingError,
    VideoQuotaExceededError,
    VideoSegmentConflictError,
    VideoSegmentTooLargeError,
    VideoStoreUnavailableError,
    VideoTicketInvalidError,
    VideoUploadGoneError,
    VideoUploadNotAbortedError,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

#: What each upload error says to the host; None where a ledger row or nothing says it.
REFUSAL_OF: dict[type[RecordUploadError], VideoRefusal | None] = {
    RecordUploadError: VideoRefusal.REJECTED,
    VideoSegmentTooLargeError: VideoRefusal.TOO_LARGE,
    VideoQuotaExceededError: VideoRefusal.SESSION_FULL,
    VideoSegmentConflictError: VideoRefusal.REJECTED,
    VideoStoreUnavailableError: VideoRefusal.STORE_UNREACHABLE,
    VideoUploadNotAbortedError: VideoRefusal.STORE_UNREACHABLE,
    VideoAttemptsExceededError: None,
    VideoPartsMissingError: None,
    VideoUploadGoneError: None,
    VideoObjectRejectedError: None,
    # Raised where the host's page puts a part, never at presign.
    VideoDiskFullError: None,
    VideoTicketInvalidError: None,
    # The host's own camera, which presign never sees.
    VideoGapError: None,
}


class OfferedSegment(Protocol):
    take_index: int
    segment_index: int
    sha256: str | None
    duration_sec: float


_Answer = TypeVar("_Answer", bound=GuestVideoTarget | None)


def _refusal_of(exc: Exception) -> VideoRefusal | None:
    if isinstance(exc, VideoQuotaExceededError) and exc.limit == "live_take":
        return None  # The take is still getting longer, so the guest's page tries again.
    if isinstance(exc, VideoStoreUnavailableError) and exc.purge_owed:
        return None
    if isinstance(exc, CodedError) and exc.code == "record_consent_required":
        return VideoRefusal.NOT_AGREED
    if isinstance(exc, RecordUploadError) and exc.code != "take_discarded":
        return REFUSAL_OF.get(type(exc))
    return None


def _note(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    segment: OfferedSegment,
    reason: VideoRefusal | None,
) -> None:
    """Keep or (with no reason) clear the slot's refusal; a failure is only logged."""
    try:
        store = cached_video_segment_store(
            sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
        )
        key = VideoSegmentKey(session_id, segment.take_index, participant_id, segment.segment_index)
        if reason is None:
            store.clear_refusal(key)
            return
        session = RecordSessionService(ws.project, session_id=session_id)
        takes = RecordSnapshot.model_validate(session.snapshot()).takes
        if any(take.take_index == segment.take_index for take in takes):
            store.note_refusal(
                key,
                sha256=segment.sha256 or "",
                reason=reason,
                duration_sec=segment.duration_sec,
            )
    except Exception as exc:
        log.warning("could not note a camera video refusal (%s)", type(exc).__name__)


@contextmanager
def noting_refusal(
    ws: ProjectWorkspace, session_id: str, participant_id: str, segment: OfferedSegment
) -> Iterator[Callable[[_Answer], _Answer]]:
    """Note the refusal raised inside, or the answer passed to the yielded function."""

    def answered(answer: _Answer) -> _Answer:
        reason = VideoRefusal.HOST_AWAY if answer is None else None
        _note(ws, session_id, participant_id, segment, reason)
        return answer

    try:
        yield answered
    except Exception as exc:
        reason = _refusal_of(exc)
        if reason is not None:
            _note(ws, session_id, participant_id, segment, reason)
        raise


__all__ = ["REFUSAL_OF", "OfferedSegment", "noting_refusal"]
