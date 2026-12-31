from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from podcast_mcp.services.record.state import MEDIA_SERVER_RECORDED_CAP
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.util.object_store import MULTIPART_PART_BYTES

if TYPE_CHECKING:
    from podcast_mcp.services.record.video_segment_store import VideoSegmentRow

VIDEO_SEGMENT_MAX_BYTES = 4 * 1024**3
VIDEO_PART_BYTES = MULTIPART_PART_BYTES
VIDEO_MAX_PARTS = VIDEO_SEGMENT_MAX_BYTES // VIDEO_PART_BYTES
VIDEO_PRESIGN_TTL_S = 15 * 60
#: Twice the highest bit rate a page records at (4K60, 50 Mbit/s), in bytes a second.
VIDEO_MAX_BYTES_PER_SEC = 2 * 50_000_000 // 8
#: What a segment may hold on top of its rate, which a very short one needs.
VIDEO_SEGMENT_OVERHEAD_BYTES = 16 * 1024**2
VIDEO_INDEX_MAX = 4095
VIDEO_PARTICIPANT_MAX_ROWS = 512
VIDEO_SESSION_MAX_ROWS = 4096
VIDEO_OPEN_EXPIRY_S = 3 * 24 * 3600
VIDEO_MAX_ATTEMPTS = 3
VIDEO_START_MAX_SEC = 86_400.0
VIDEO_DURATION_MAX_SEC = 900.0
VIDEO_RUNG_ID_MAX_CHARS = 32
#: While a room is open, a refusal that may pass by itself (the host's page away, the store
#: unreachable) is not counted until it is this old.
VIDEO_REFUSAL_BLIP_S = 60


class VideoSegmentTooLargeError(RecordUploadError):
    code = "video_segment_too_large"


class VideoQuotaExceededError(RecordUploadError):
    """Over a limit. ``live_take`` may pass later, as the take grows; ``session`` never does."""

    code = "video_quota_exceeded"

    def __init__(self, message: str, *, limit: Literal["session", "live_take"]) -> None:
        super().__init__(message)
        self.limit = limit
        if limit == "session":
            self.code = "video_session_full"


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

    def __init__(self, message: str, *, purge_owed: bool = False) -> None:
        super().__init__(message)
        self.purge_owed = purge_owed


class VideoTicketInvalidError(RecordUploadError):
    code = "video_ticket_invalid"


class VideoDiskFullError(RecordUploadError):
    code = "disk_full"


class VideoGapError(RecordUploadError):
    """The host's page is further than the file here, whose size the message tells."""

    code = "video_gap"


class VideoUploadNotAbortedError(VideoStoreUnavailableError):
    def __init__(self, row: VideoSegmentRow) -> None:
        super().__init__("the replaced video upload is still open")
        self.row = row


def _byte_count(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RecordUploadError(f"invalid {name}")
    return value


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


@dataclass(frozen=True)
class TakeSpan:
    """How long a take has lasted from Start, pauses included, and whether it has yet to stop.

    Pauses count because a page that was offline records through one it never heard of.
    """

    lasted_sec: float
    live: bool


def check_video_rate(declared_bytes: int, duration_sec: float) -> None:
    most = int(duration_sec * VIDEO_MAX_BYTES_PER_SEC) + VIDEO_SEGMENT_OVERHEAD_BYTES
    if declared_bytes > most:
        raise VideoSegmentTooLargeError("video segment too large for its length")


def check_video_take_sum(own_sec: float, room_sec: float, take: TakeSpan) -> None:
    """Declared lengths in one take: one guest's *own_sec* and every guest's *room_sec*.

    A guest's sum may pass the take's length by one longest segment. All guests together get
    that much for each of the most people any room records, so that one guest link's many ids
    share one bound. While the take runs its length grows, so what is over now may go in later.
    """
    most = take.lasted_sec + VIDEO_DURATION_MAX_SEC
    if own_sec > most or room_sec > most * MEDIA_SERVER_RECORDED_CAP:
        raise VideoQuotaExceededError(
            "more video than the take lasted",
            limit="live_take" if take.live else "session",
        )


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


__all__ = [
    "VIDEO_DURATION_MAX_SEC",
    "VIDEO_INDEX_MAX",
    "VIDEO_MAX_ATTEMPTS",
    "VIDEO_MAX_BYTES_PER_SEC",
    "VIDEO_MAX_PARTS",
    "VIDEO_OPEN_EXPIRY_S",
    "VIDEO_PARTICIPANT_MAX_ROWS",
    "VIDEO_PART_BYTES",
    "VIDEO_PRESIGN_TTL_S",
    "VIDEO_RUNG_ID_MAX_CHARS",
    "VIDEO_SEGMENT_MAX_BYTES",
    "VIDEO_SEGMENT_OVERHEAD_BYTES",
    "VIDEO_SESSION_MAX_ROWS",
    "VIDEO_START_MAX_SEC",
    "TakeSpan",
    "VideoAttemptsExceededError",
    "VideoDiskFullError",
    "VideoGapError",
    "VideoObjectRejectedError",
    "VideoPartsMissingError",
    "VideoQuotaExceededError",
    "VideoSegmentConflictError",
    "VideoSegmentTooLargeError",
    "VideoStoreUnavailableError",
    "VideoTicketInvalidError",
    "VideoUploadGoneError",
    "VideoUploadNotAbortedError",
    "check_video_declared",
    "check_video_rate",
    "check_video_take_sum",
    "check_video_timing",
    "parse_video_index",
    "video_part_count",
]
