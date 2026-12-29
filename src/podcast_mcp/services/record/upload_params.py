"""Limits of a record upload and the parsers for its request values."""

from __future__ import annotations

import hashlib
import re

from podcast_mcp.services.record.state import ROOM_TONE_DURATION_SEC
from podcast_mcp.services.record.upload_errors import RecordUploadError

KEEPER_SAMPLE_RATE = 48_000
JOIN_OFFSET_MAX_MS = 24 * 60 * 60 * 1000
# Encoder clip regions (sample peak) sent with a segment's final part.
CLIPPING_MAX_REGIONS = 100
CLIPPING_PARAM_MAX_CHARS = 4096
RECORD_UPLOAD_MAX_PARTS = 256
UPLOAD_KIND_KEEPER = "keeper"
UPLOAD_KIND_ROOM_TONE = "room_tone"
# The one-minute bed plus slack for a late stop; sent as 30 s parts, so no part nears the part cap.
ROOM_TONE_MAX_DURATION_SEC = ROOM_TONE_DURATION_SEC + 10
ROOM_TONE_MAX_PCM_BYTES = KEEPER_SAMPLE_RATE * 2 * ROOM_TONE_MAX_DURATION_SEC
_SAFE_ID = re.compile(r"^p_[A-Za-z0-9]+$")
_SAFE_SESSION = re.compile(r"^[A-Za-z0-9._-]+$")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_upload_index(value: int | str, *, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RecordUploadError(f"invalid {name}") from exc
    if parsed < 0:
        raise RecordUploadError(f"invalid {name}")
    return parsed


def parse_join_offset_ms(value: int | str) -> int:
    parsed = parse_upload_index(value, name="join_offset_ms")
    if parsed > JOIN_OFFSET_MAX_MS:
        raise RecordUploadError("join_offset_ms too large")
    return parsed


def parse_clipping_regions(value: str) -> list[list[int]]:
    """Parse ``a-b,c-d`` (segment-relative ms) into ascending, disjoint spans."""
    text = str(value)
    if len(text) > CLIPPING_PARAM_MAX_CHARS:
        raise RecordUploadError("clipping too long")
    if not text:
        return []
    spans: list[list[int]] = []
    previous_end = 0
    for chunk in text.split(","):
        start_text, sep, end_text = chunk.partition("-")
        if not sep:
            raise RecordUploadError("clipping span needs start-end")
        start = parse_upload_index(start_text, name="clipping")
        end = parse_upload_index(end_text, name="clipping")
        if end <= start:
            raise RecordUploadError("clipping span must end after it starts")
        if end > JOIN_OFFSET_MAX_MS:
            raise RecordUploadError("clipping span too large")
        if start < previous_end:
            raise RecordUploadError("clipping spans must be ascending and disjoint")
        spans.append([start, end])
        previous_end = end
        if len(spans) > CLIPPING_MAX_REGIONS:
            raise RecordUploadError("too many clipping spans")
    return spans


def parse_participant_id(value: str) -> str:
    pid = str(value or "").strip()
    if pid != "p_host" and not _SAFE_ID.fullmatch(pid):
        raise RecordUploadError("invalid participant_id")
    return pid


def parse_session_id(value: str) -> str:
    sid = str(value or "").strip()
    if not _SAFE_SESSION.fullmatch(sid) or sid in {".", ".."}:
        raise RecordUploadError("invalid session_id")
    return sid


_INPUT_DEVICE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def parse_input_device(value: str | None) -> str | None:
    """An opaque input-device key, or None when absent or malformed; never a refusal."""
    text = (value or "").strip()
    return text if _INPUT_DEVICE.fullmatch(text) else None


def parse_upload_kind(value: str | None) -> str:
    raw = str(value or UPLOAD_KIND_KEEPER).strip().lower()
    if raw in ("", UPLOAD_KIND_KEEPER):
        return UPLOAD_KIND_KEEPER
    if raw == UPLOAD_KIND_ROOM_TONE:
        return UPLOAD_KIND_ROOM_TONE
    raise RecordUploadError("invalid kind")
