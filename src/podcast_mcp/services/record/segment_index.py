"""The bound every upload route puts on a segment index from outside."""

from __future__ import annotations

from podcast_mcp.services.record.state import MAX_KEEPER_SEGMENTS
from podcast_mcp.services.record.upload_errors import RecordUploadError


def parse_segment_index(value: int | str) -> int:
    """A segment index from outside, below ``MAX_KEEPER_SEGMENTS``."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RecordUploadError("invalid segment_index") from exc
    if not 0 <= parsed < MAX_KEEPER_SEGMENTS:
        raise RecordUploadError("invalid segment_index")
    return parsed
