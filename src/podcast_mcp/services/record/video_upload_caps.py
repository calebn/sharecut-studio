from __future__ import annotations

import math

from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.util.object_store import MULTIPART_PART_BYTES

VIDEO_SEGMENT_MAX_BYTES = 4 * 1024**3
VIDEO_PENDING_QUOTA_FACTOR = 2
VIDEO_PART_BYTES = MULTIPART_PART_BYTES
VIDEO_MAX_PARTS = VIDEO_SEGMENT_MAX_BYTES // VIDEO_PART_BYTES
VIDEO_PRESIGN_TTL_S = 15 * 60
VIDEO_PARTICIPANT_PENDING_BYTES = 16 * 1024**3
VIDEO_PARTICIPANT_SESSION_BYTES = 64 * 1024**3
VIDEO_SESSION_BYTES = 256 * 1024**3
VIDEO_INDEX_MAX = 4095
VIDEO_OPEN_EXPIRY_S = 3 * 24 * 3600
VIDEO_MAX_ATTEMPTS = 3
VIDEO_START_MAX_SEC = 86_400.0
VIDEO_DURATION_MAX_SEC = 900.0
VIDEO_RUNG_ID_MAX_CHARS = 32


class VideoSegmentTooLargeError(RecordUploadError):
    code = "video_segment_too_large"


class VideoQuotaExceededError(RecordUploadError):
    code = "video_quota_exceeded"


class VideoSegmentConflictError(RecordUploadError):
    code = "video_segment_conflict"


class VideoAttemptsExceededError(RecordUploadError):
    code = "video_attempts_exceeded"


class VideoPartsMissingError(RecordUploadError):
    code = "video_parts_missing"


class VideoUploadGoneError(RecordUploadError):
    code = "video_upload_gone"


class VideoObjectRejectedError(RecordUploadError):
    code = "video_object_rejected"


class VideoStoreUnavailableError(RecordUploadError):
    code = "video_store_error"


def _byte_count(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RecordUploadError(f"invalid {name}")
    return value


def video_pending_quota(projected_bytes: int) -> int:
    return VIDEO_PENDING_QUOTA_FACTOR * _byte_count(projected_bytes, name="projected_bytes")


def video_projected_bytes(recorded_participants: int) -> int:
    count = _byte_count(recorded_participants, name="recorded_participants")
    return VIDEO_PARTICIPANT_PENDING_BYTES * count


def parse_video_index(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecordUploadError(f"invalid {name}")
    if value < 0 or value > VIDEO_INDEX_MAX:
        raise RecordUploadError(f"invalid {name}")
    return value


def _is_finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def check_video_timing(start_session_sec: float, duration_sec: float) -> tuple[float, float]:
    for label, value in (("start_session_sec", start_session_sec), ("duration_sec", duration_sec)):
        if isinstance(value, bool) or not isinstance(value, int | float) or not _is_finite(value):
            raise RecordUploadError(f"invalid {label}")
    if not 0 <= start_session_sec <= VIDEO_START_MAX_SEC:
        raise RecordUploadError("invalid start_session_sec")
    if not 0 < duration_sec <= VIDEO_DURATION_MAX_SEC:
        raise RecordUploadError("invalid duration_sec")
    return float(start_session_sec), float(duration_sec)


def video_part_count(declared_bytes: int) -> int:
    declared = _byte_count(declared_bytes, name="declared_bytes")
    return max(1, -(-declared // VIDEO_PART_BYTES))


def check_video_declared(declared_bytes: int) -> int:
    declared = _byte_count(declared_bytes, name="declared_bytes")
    if declared == 0:
        raise RecordUploadError("invalid declared_bytes")
    if declared > VIDEO_SEGMENT_MAX_BYTES or video_part_count(declared) > VIDEO_MAX_PARTS:
        raise VideoSegmentTooLargeError("video segment too large")
    return declared


def check_video_segment(
    declared_bytes: int, *, pending_bytes: int, projected_bytes: int, own_bytes: int = 0
) -> None:
    declared = check_video_declared(declared_bytes)
    pending = _byte_count(pending_bytes, name="pending_bytes")
    own = _byte_count(own_bytes, name="own_bytes")
    if max(0, pending - own) + declared > video_pending_quota(projected_bytes):
        raise RecordUploadError("pending upload quota exceeded")


__all__ = [
    "VIDEO_DURATION_MAX_SEC",
    "VIDEO_INDEX_MAX",
    "VIDEO_MAX_ATTEMPTS",
    "VIDEO_MAX_PARTS",
    "VIDEO_OPEN_EXPIRY_S",
    "VIDEO_PARTICIPANT_PENDING_BYTES",
    "VIDEO_PARTICIPANT_SESSION_BYTES",
    "VIDEO_PART_BYTES",
    "VIDEO_PENDING_QUOTA_FACTOR",
    "VIDEO_PRESIGN_TTL_S",
    "VIDEO_RUNG_ID_MAX_CHARS",
    "VIDEO_SEGMENT_MAX_BYTES",
    "VIDEO_SESSION_BYTES",
    "VIDEO_START_MAX_SEC",
    "VideoAttemptsExceededError",
    "VideoObjectRejectedError",
    "VideoPartsMissingError",
    "VideoQuotaExceededError",
    "VideoSegmentConflictError",
    "VideoSegmentTooLargeError",
    "VideoStoreUnavailableError",
    "VideoUploadGoneError",
    "check_video_declared",
    "check_video_segment",
    "check_video_timing",
    "parse_video_index",
    "video_part_count",
    "video_pending_quota",
    "video_projected_bytes",
]
