"""The rows and totals of the video segment ledger, and the checks on what goes into it."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import NamedTuple

from podcast_mcp.services.record.upload import (
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_direct import video_segment_relpath
from podcast_mcp.services.record.video_segment_states import (
    FILE_ACK_STATES,
    VideoRefusal,
    VideoSegmentReason,
    VideoSegmentState,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_RUNG_ID_MAX_CHARS,
    parse_video_index,
)
from podcast_mcp.util.fingerprint import FileStamp

_SHA256 = re.compile(r"[0-9a-f]{64}")
_RUNG = re.compile(r"[A-Za-z0-9_-]+")


class VideoSegmentKey(NamedTuple):
    session_id: str
    take_index: int
    participant_id: str
    segment_index: int


@dataclass(frozen=True)
class VideoSegmentRow:
    session_id: str
    take_index: int
    participant_id: str
    segment_index: int
    sha256: str
    declared_bytes: int
    object_key: str
    upload_id: str | None
    start_session_sec: float
    duration_sec: float
    rung_id: str
    state: VideoSegmentState
    reason: str | None
    attempts: int
    retry_after_ns: int
    probe_json: str | None
    relpath: str | None
    media_id: str | None
    created_ns: int
    updated_ns: int
    acked_ns: int | None
    landed_ns: int | None
    resumed_ns: int
    purge_owed: bool
    land_attempts: int
    #: Size and mtime the file had when its bytes were last read back and matched.
    file_stamp: str | None

    @property
    def key(self) -> VideoSegmentKey:
        return VideoSegmentKey(
            self.session_id, self.take_index, self.participant_id, self.segment_index
        )

    @property
    def file_ack(self) -> bool:
        return self.state in FILE_ACK_STATES

    @property
    def landed(self) -> bool:
        return self.state is VideoSegmentState.LANDED

    @property
    def land_failed(self) -> bool:
        return self.state is VideoSegmentState.LAND_FAILED


@dataclass(frozen=True)
class ReserveResult:
    row: VideoSegmentRow
    created: bool
    replaced: VideoSegmentRow | None = None


@dataclass(frozen=True)
class TransitionResult:
    row: VideoSegmentRow | None
    applied: bool


@dataclass(frozen=True)
class VideoUsage:
    participant_pending_bytes: int
    participant_live_bytes: int
    session_live_bytes: int


@dataclass(frozen=True)
class VideoSegmentTotal:
    """How long one person's segments in one take, state and reason are together."""

    participant_id: str
    take_index: int
    state: VideoSegmentState
    reason: str | None
    #: An ``open`` row whose part URLs have all run out.
    lapsed: bool
    duration_sec: float
    #: An ``open`` row whose parts go to the host's page, not the bucket.
    to_host: bool = False


@dataclass(frozen=True)
class VideoRefusalTotal:
    """How long one person's refused segments in one take, for one reason, are together."""

    participant_id: str
    take_index: int
    reason: VideoRefusal
    duration_sec: float


class VideoTotals(NamedTuple):
    segments: list[VideoSegmentTotal]
    refusals: list[VideoRefusalTotal]


def row_of(raw: sqlite3.Row) -> VideoSegmentRow:
    return VideoSegmentRow(
        session_id=str(raw["session_id"]),
        take_index=int(raw["take_index"]),
        participant_id=str(raw["participant_id"]),
        segment_index=int(raw["segment_index"]),
        sha256=str(raw["sha256"]),
        declared_bytes=int(raw["declared_bytes"]),
        object_key=str(raw["object_key"]),
        upload_id=None if raw["upload_id"] is None else str(raw["upload_id"]),
        start_session_sec=float(raw["start_session_sec"]),
        duration_sec=float(raw["duration_sec"]),
        rung_id=str(raw["rung_id"]),
        state=VideoSegmentState(raw["state"]),
        reason=None if raw["reason"] is None else str(raw["reason"]),
        attempts=int(raw["attempts"]),
        retry_after_ns=int(raw["retry_after_ns"]),
        probe_json=None if raw["probe_json"] is None else str(raw["probe_json"]),
        relpath=None if raw["relpath"] is None else str(raw["relpath"]),
        media_id=None if raw["media_id"] is None else str(raw["media_id"]),
        created_ns=int(raw["created_ns"]),
        updated_ns=int(raw["updated_ns"]),
        acked_ns=None if raw["acked_ns"] is None else int(raw["acked_ns"]),
        landed_ns=None if raw["landed_ns"] is None else int(raw["landed_ns"]),
        resumed_ns=int(raw["resumed_ns"]),
        purge_owed=bool(raw["purge_owed"]),
        land_attempts=int(raw["land_attempts"]),
        file_stamp=None if raw["file_stamp"] is None else str(raw["file_stamp"]),
    )


class StagedFile(NamedTuple):
    """What is known of a file that was just saved."""

    probe_json: str
    #: See ``stamp_text``.
    file_stamp: str


def stamp_text(stamp: FileStamp) -> str:
    """A ``file_stamp`` cell."""
    return f"{stamp.size}:{stamp.mtime_ns}"


def checked_key(key: VideoSegmentKey) -> VideoSegmentKey:
    return VideoSegmentKey(
        parse_session_id(key.session_id),
        parse_video_index(key.take_index, name="take_index"),
        parse_participant_id(key.participant_id),
        parse_video_index(key.segment_index, name="segment_index"),
    )


def checked_sha(sha256: str) -> str:
    if not isinstance(sha256, str):
        raise RecordUploadError("invalid sha256")
    digest = sha256.strip().lower()
    if not _SHA256.fullmatch(digest):
        raise RecordUploadError("invalid sha256")
    return digest


def checked_rung(rung_id: str) -> str:
    if not isinstance(rung_id, str):
        raise RecordUploadError("invalid rung_id")
    rung = rung_id.strip()
    if not rung or len(rung) > VIDEO_RUNG_ID_MAX_CHARS or not _RUNG.fullmatch(rung):
        raise RecordUploadError("invalid rung_id")
    return rung


def checked_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    try:
        return VideoSegmentReason(reason).value
    except ValueError:
        raise RecordUploadError("invalid reason") from None


def checked_state(state: str) -> VideoSegmentState:
    try:
        return VideoSegmentState(state)
    except ValueError:
        raise RecordUploadError("invalid state") from None


def checked_upload_id(upload_id: object) -> str:
    if not isinstance(upload_id, str) or not upload_id.strip():
        raise RecordUploadError("invalid upload_id")
    return upload_id.strip()


def checked_relpath(relpath: object, slot: VideoSegmentKey, digest: str) -> str | None:
    if relpath is None:
        return None
    expected = video_segment_relpath(
        slot.session_id, slot.participant_id, slot.take_index, slot.segment_index, digest
    )
    if relpath != expected:
        raise RecordUploadError("invalid relpath")
    return str(relpath)


def checked_media_id(media_id: object) -> str | None:
    if media_id is None:
        return None
    if not isinstance(media_id, str):
        raise RecordUploadError("invalid media_id")
    return media_id.strip() or None
