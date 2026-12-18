from __future__ import annotations

from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.util.object_store import MULTIPART_PART_BYTES

VIDEO_SEGMENT_MAX_BYTES = 4 * 1024**3
VIDEO_PENDING_QUOTA_FACTOR = 2
VIDEO_PART_BYTES = MULTIPART_PART_BYTES
VIDEO_MAX_PARTS = VIDEO_SEGMENT_MAX_BYTES // VIDEO_PART_BYTES
VIDEO_PRESIGN_TTL_S = 15 * 60


def _byte_count(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RecordUploadError(f"invalid {name}")
    return value


def video_pending_quota(projected_bytes: int) -> int:
    return VIDEO_PENDING_QUOTA_FACTOR * _byte_count(projected_bytes, name="projected_bytes")


def video_part_count(declared_bytes: int) -> int:
    declared = _byte_count(declared_bytes, name="declared_bytes")
    return max(1, -(-declared // VIDEO_PART_BYTES))


def check_video_declared(declared_bytes: int) -> int:
    declared = _byte_count(declared_bytes, name="declared_bytes")
    if declared == 0:
        raise RecordUploadError("invalid declared_bytes")
    if declared > VIDEO_SEGMENT_MAX_BYTES or video_part_count(declared) > VIDEO_MAX_PARTS:
        raise RecordUploadError("video segment too large")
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
    "VIDEO_MAX_PARTS",
    "VIDEO_PART_BYTES",
    "VIDEO_PENDING_QUOTA_FACTOR",
    "VIDEO_PRESIGN_TTL_S",
    "VIDEO_SEGMENT_MAX_BYTES",
    "check_video_declared",
    "check_video_segment",
    "video_part_count",
    "video_pending_quota",
]
