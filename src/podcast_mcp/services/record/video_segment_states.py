"""States of a guest video segment in the ledger, and the moves between them."""

from __future__ import annotations

from enum import StrEnum


class VideoSegmentState(StrEnum):
    OPEN = "open"
    COMPLETING = "completing"
    UPLOADED = "uploaded"
    STAGED = "staged"
    LANDED = "landed"
    FAILED = "failed"
    LAND_FAILED = "land_failed"
    REFUSED = "refused"
    DISCARDED = "discarded"
    EXPIRED = "expired"


class VideoSegmentReason(StrEnum):
    TAKE_OPEN = "take_open"
    WAITING_AUDIO = "waiting_audio"
    DISK_FULL = "disk_full"
    PROBE_TOOL_MISSING = "probe_tool_missing"
    STORE_UNREACHABLE = "store_unreachable"
    PROJECT_BUSY = "project_busy"
    SHA256_MISMATCH = "sha256_mismatch"
    OBJECT_REJECTED = "object_rejected"
    NOT_VIDEO = "not_video"
    SEGMENT_OVERLAP = "segment_overlap"
    SEGMENT_CONFLICT = "segment_conflict"
    PROJECT_REFUSED = "project_refused"
    CONSENT_WITHDRAWN = "consent_withdrawn"
    PERSON_REMOVED = "person_removed"
    NOT_RECORDED_ROLE = "not_recorded_role"
    FILE_MISSING = "file_missing"
    PROBE_UNREADABLE = "probe_unreadable"


_S = VideoSegmentState

TRANSITIONS: dict[VideoSegmentState, frozenset[VideoSegmentState]] = {
    _S.OPEN: frozenset({_S.COMPLETING, _S.EXPIRED, _S.REFUSED, _S.DISCARDED}),
    _S.COMPLETING: frozenset({_S.UPLOADED, _S.OPEN, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.UPLOADED: frozenset({_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.STAGED: frozenset({_S.LANDED, _S.LAND_FAILED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.LAND_FAILED: frozenset({_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.FAILED: frozenset({_S.REFUSED, _S.DISCARDED}),
    _S.EXPIRED: frozenset({_S.REFUSED, _S.DISCARDED}),
    _S.LANDED: frozenset(),
    _S.REFUSED: frozenset(),
    _S.DISCARDED: frozenset(),
}

CLEARING_MOVES = frozenset({(_S.STAGED, _S.FAILED), (_S.LAND_FAILED, _S.FAILED)})
WORK_STATES = (_S.OPEN, _S.COMPLETING, _S.UPLOADED, _S.STAGED, _S.LAND_FAILED)
REPLACEABLE = frozenset({_S.OPEN, _S.FAILED, _S.EXPIRED})
PURGE_STATES = frozenset({_S.REFUSED, _S.DISCARDED, _S.EXPIRED})
FILE_ACK_STATES = frozenset({_S.STAGED, _S.LAND_FAILED, _S.LANDED})
