"""Deterministic object-store key helpers for direct-to-storage record uploads (#3710)."""

from __future__ import annotations

import hmac
import re

from podcast_mcp.services.record.upload import (
    RECORD_UPLOAD_MAX_PARTS,
    UPLOAD_KIND_KEEPER,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
)

DIRECT_UPLOAD_PRESIGN_TTL_S = 600
_VALID_KINDS = frozenset({UPLOAD_KIND_KEEPER, UPLOAD_KIND_ROOM_TONE})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _non_neg_int(value: int, *, name: str) -> int:
    if isinstance(value, bool):
        raise RecordUploadError(f"invalid {name}")
    return parse_upload_index(value, name=name)


def direct_upload_object_key(
    session_id: str,
    kind: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    part_seq: int,
    sha256: str,
) -> str:
    """Build the canonical object key for one direct-uploaded recording part."""
    sid = parse_session_id(session_id)
    if kind not in _VALID_KINDS:
        raise RecordUploadError("invalid kind")
    pid = parse_participant_id(participant_id)
    take_idx = _non_neg_int(take_index, name="take_index")
    seg_idx = _non_neg_int(segment_index, name="segment_index")
    part_idx = _non_neg_int(part_seq, name="part_seq")
    if part_idx >= RECORD_UPLOAD_MAX_PARTS:
        raise RecordUploadError("part_seq exceeds max parts")
    digest = sha256 if isinstance(sha256, str) else ""
    if not _SHA256_RE.fullmatch(digest):
        raise RecordUploadError("invalid sha256")
    return f"rec-uploads/{sid}/{kind}/{pid}/{take_idx}/{seg_idx}/{part_idx}-{digest[:16]}.part"


def verify_direct_upload_key(
    claimed_key: str,
    *,
    session_id: str,
    kind: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    part_seq: int,
    sha256: str,
) -> bool:
    """Constant-time check that ``claimed_key`` matches the canonical key for these fields."""
    if not isinstance(claimed_key, str):
        return False
    try:
        expected = direct_upload_object_key(
            session_id,
            kind,
            participant_id,
            take_index,
            segment_index,
            part_seq,
            sha256,
        )
    except RecordUploadError:
        return False
    return hmac.compare_digest(claimed_key, expected)


__all__ = [
    "DIRECT_UPLOAD_PRESIGN_TTL_S",
    "direct_upload_object_key",
    "verify_direct_upload_key",
]
