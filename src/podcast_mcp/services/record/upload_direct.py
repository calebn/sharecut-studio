"""Deterministic object-store key helpers for direct-to-storage record uploads (#3710)."""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass

from podcast_mcp.services.record.segment_index import parse_segment_index
from podcast_mcp.services.record.upload import (
    RECORD_UPLOAD_MAX_PARTS,
    UPLOAD_KIND_KEEPER,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PART_BYTES,
    VIDEO_PRESIGN_TTL_S,
    check_video_declared,
    video_part_count,
)
from podcast_mcp.util.object_store import PartChecksumMode, PartStore

DIRECT_UPLOAD_PRESIGN_TTL_S = 600
_VALID_KINDS = frozenset({UPLOAD_KIND_KEEPER, UPLOAD_KIND_ROOM_TONE})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BUCKET_ROOT = "rec-uploads/"
#: Keys of video that came straight from the guest's page (#6041): the host's own folder
#: holds it (``video_peer_store.py``), never a bucket.
PEER_VIDEO_ROOT = "peer-uploads/"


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
    seg_idx = parse_segment_index(_non_neg_int(segment_index, name="segment_index"))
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


@dataclass(frozen=True)
class VideoMultipartPlan:
    object_key: str
    upload_id: str
    part_bytes: int
    part_count: int
    checksum: PartChecksumMode
    presign_ttl_s: int
    resumed: bool


def _video_key_parts(
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str | None,
    *,
    allow_open: bool = False,
) -> tuple[str, str, int, int, str]:
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    take_idx = _non_neg_int(take_index, name="take_index")
    seg_idx = _non_neg_int(segment_index, name="segment_index")
    if sha256 is None or sha256 == "":
        if not allow_open:
            raise RecordUploadError("invalid sha256")
        return sid, pid, take_idx, seg_idx, ""
    digest = sha256 if isinstance(sha256, str) else ""
    if not _SHA256_RE.fullmatch(digest):
        raise RecordUploadError("invalid sha256")
    return sid, pid, take_idx, seg_idx, digest


def is_peer_video_key(object_key: str) -> bool:
    """Whether the host's own folder holds this object, not the bucket."""
    return object_key.startswith(PEER_VIDEO_ROOT)


def is_open_video_key(object_key: str) -> bool:
    """Whether this object key uses the unsealed ``-open.mp4`` slot name."""
    return object_key.endswith("-open.mp4")


def video_segment_object_key(
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str | None = None,
    *,
    peer: bool = False,
) -> str:
    sid, pid, take_idx, seg_idx, digest = _video_key_parts(
        session_id, participant_id, take_index, segment_index, sha256, allow_open=True
    )
    tail = f"{digest[:16]}.mp4" if digest else "open.mp4"
    return (
        f"{PEER_VIDEO_ROOT if peer else _BUCKET_ROOT}{sid}/video/{pid}/{take_idx}/{seg_idx}-{tail}"
    )


def video_segment_relpath(
    session_id: str, participant_id: str, take_index: int, segment_index: int, sha256: str
) -> str:
    sid, pid, take_idx, seg_idx, digest = _video_key_parts(
        session_id, participant_id, take_index, segment_index, sha256
    )
    return f"media/video_segments/{sid}/{pid}/take-{take_idx}-seg-{seg_idx}-{digest[:16]}.mp4"


def verify_video_segment_key(
    claimed_key: str,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str | None = None,
    allow_open: bool = False,
) -> bool:
    if not isinstance(claimed_key, str):
        return False
    peer = is_peer_video_key(claimed_key)
    try:
        expected = video_segment_object_key(
            session_id,
            participant_id,
            take_index,
            segment_index,
            sha256,
            peer=peer,
        )
    except RecordUploadError:
        return False
    if hmac.compare_digest(claimed_key, expected):
        return True
    if not allow_open or not sha256:
        return False
    open_expected = video_segment_object_key(
        session_id,
        participant_id,
        take_index,
        segment_index,
        None,
        peer=peer,
    )
    return hmac.compare_digest(claimed_key, open_expected)


def plan_video_multipart(
    client: PartStore,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    declared_bytes: int,
    sha256: str | None = None,
    *,
    peer: bool = False,
) -> VideoMultipartPlan:
    key = video_segment_object_key(
        session_id, participant_id, take_index, segment_index, sha256, peer=peer
    )
    check_video_declared(declared_bytes)
    mode = client.probe_part_checksum_mode()
    count = video_part_count(declared_bytes)
    for ref in client.list_multipart_uploads(key):
        if ref.object_key == key:
            return VideoMultipartPlan(
                key, ref.upload_id, VIDEO_PART_BYTES, count, mode, VIDEO_PRESIGN_TTL_S, True
            )
    upload_id = client.create_multipart(key, content_type="video/mp4", checksum=mode)
    return VideoMultipartPlan(
        key, upload_id, VIDEO_PART_BYTES, count, mode, VIDEO_PRESIGN_TTL_S, False
    )
