"""Pydantic response schemas for Studio record, document sync, and remote MCP routes (#3123)."""

from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired

from pydantic import BaseModel, Field

from podcast_mcp.gui.response_schemas import RecordLandResultSummary
from podcast_mcp.gui.response_schemas_record_inbox import RecordInboxItemResponse
from podcast_mcp.gui.response_schemas_record_removed_send import RecordRemovedSendResponse
from podcast_mcp.gui.schemas import ProjectView
from podcast_mcp.services.record import (
    CLIPPING_PARAM_MAX_CHARS,
    RecordedUntil,
    RecordRole,
    RecoveryLinkSummary,
    RecoveryStatus,
    RemovedAudio,
    SessionVideo,
    VideoStatus,
)
from podcast_mcp.services.record import RemovedPerson as SessionRemovedPerson
from podcast_mcp.services.session_sync import CommandAuditWire


class RecordPauseEntryResponse(BaseModel):
    """Pause/resume interval inside a recording take."""

    seq: int
    pause_wall_ms: int
    resume_wall_ms: int | None = None
    pause_reason: Literal["host_reconnect"] | None = None


class RecordConsentWindowResponse(BaseModel):
    """A stretch of one take during which a recorded participant had consented."""

    start_wall_ms: int
    end_wall_ms: int | None = None


class RecordTakeStateResponse(BaseModel):
    """Take state inside a host record room snapshot."""

    take_index: int
    session_start_wall_ms: int
    session_start_iso: str
    stopped_wall_ms: int | None = None
    pauses: list[RecordPauseEntryResponse] = Field(default_factory=list)
    consented_participant_ids: list[str]
    segment_reports: dict[str, int] = Field(default_factory=dict)
    excluded_segments: dict[str, list[int]] = Field(default_factory=dict)
    video_left: dict[str, int | None] = Field(default_factory=dict)
    consent_windows: dict[str, list[RecordConsentWindowResponse]] = Field(default_factory=dict)
    discarded: bool = False


class RecordParticipantStateResponse(BaseModel):
    """Participant state inside a host record room snapshot."""

    participant_id: str
    role: RecordRole
    display_name: str
    connected: bool = False
    consented: bool | None = None
    consented_wall_ms: int | None = None
    muted: bool = False
    headphones_ack: bool = False
    storage_blocked: bool = False
    recovery_pending: bool = False
    joined_wall_ms: int
    connected_wall_ms: int | None = None
    removed: bool = False
    removed_wall_ms: int | None = None
    named_wall_ms: int | None = None
    display_label: str | None = None
    #: Read-time only: a recorded guest whose socket closed, held as Reconnecting… for 30 s.
    reconnecting_since_wall_ms: int | None = None


class RecordRoomToneRoundResponse(BaseModel):
    """Active or completed room-tone countdown round."""

    round: int
    requested_wall_ms: int
    duration_ms: int
    participant_ids: list[str] = Field(default_factory=list)


class RecordPreRollRoundResponse(BaseModel):
    """Announced Quiet-please pre-roll countdown."""

    round: int
    requested_wall_ms: int
    duration_ms: int
    participant_ids: list[str]


class RecordEndTargetResponse(BaseModel):
    """Append-at-end landing target."""

    kind: Literal["end"]


class RecordStartTargetResponse(BaseModel):
    """Insert-at-start landing target."""

    kind: Literal["start"]


class RecordInsertTargetResponse(BaseModel):
    """Insert-at-time landing target."""

    kind: Literal["insert"]
    at_sec: float


class RecordReplaceTargetResponse(BaseModel):
    """Replace-range landing target."""

    kind: Literal["replace"]
    from_sec: float
    to_sec: float
    track_ids: list[str]


RecordSessionTargetResponse = Annotated[
    RecordEndTargetResponse
    | RecordStartTargetResponse
    | RecordInsertTargetResponse
    | RecordReplaceTargetResponse,
    Field(discriminator="kind"),
]


class RecordStartBlockerResponse(BaseModel):
    """Reason host Start is currently blocked."""

    code: Literal["no_recorder", "consent_pending"]
    participant_id: str | None = None
    display_name: str | None = None


class RecordLiveCommentResponse(BaseModel):
    """A live marker/comment dropped during one of the room's takes."""

    id: str
    take_index: int
    recording_ms: int
    pressed_wall_ms: int
    created_ns: int = 0
    author: str
    body: str
    # True once the comment is on the timeline; the room keeps listing it (#5637).
    landed: bool = False


class RecordSnapshotResponse(BaseModel):
    """Wire payload for ``POST /api/record/command``."""

    version: int
    session_id: str
    state: Literal["lobby", "recording", "paused", "stopped"]
    take_index: int
    takes: list[RecordTakeStateResponse]
    participants: list[RecordParticipantStateResponse]
    caps: dict[str, int]
    host_offline_since_wall_ms: int | None = None
    host_last_beat_wall_ms: int | None = None
    pause_reason: Literal["host_reconnect"] | None = None
    host_offline_gap_ms: int | None = None
    room_tone: RecordRoomToneRoundResponse | None = None
    target: RecordSessionTargetResponse
    pre_roll: RecordPreRollRoundResponse | None = None
    pre_roll_enabled: bool
    video_enabled: bool
    recording_ms: int
    countdown_left_ms: int
    pre_roll_left_ms: int
    start_blockers: list[RecordStartBlockerResponse]
    server_time_ns: int
    watchers: int
    timeline_start_sec: float | None = None
    comments: list[RecordLiveCommentResponse]


class RecordStateResponse(RecordSnapshotResponse):
    """Wire payload for ``GET /api/record/state``."""

    unlanded_take: bool
    unlanded_takes: int
    unlanded_saving: int
    unlanded_stalled: int
    land_first_possible: bool


class RecordSessionTakeSummaryResponse(BaseModel):
    """Take duration summary in ``GET /api/record/sessions``."""

    take_index: int
    recording_ms: int


class RecordSessionRoomToneResponse(BaseModel):
    state: Literal["held", "sending", "saved", "failed", "ask", "kept"]
    track_id: str | None


class RecordSessionParticipantResponse(BaseModel):
    """Participant recovery and track summary in ``GET /api/record/sessions``."""

    participant_id: str
    display_name: str
    display_label: str | None = None
    role: str
    track_id: str | None
    recovery_status: RecoveryStatus
    missing_takes: list[int]
    landed_takes: list[int]
    land_failed_takes: list[int]
    not_recorded_takes: list[int]
    #: Takes that were on the timeline and left it by Undo or an older version.
    undone_takes: list[int] = Field(default_factory=list)
    conflict_reason: str | None
    #: Takes with a segment that arrived by the guest inbox and is not on the timeline.
    held_takes: list[int] = Field(default_factory=list)
    recovery_link: RecoveryLinkSummary | None
    room_tone: RecordSessionRoomToneResponse | None = None
    recorded_until: list[RecordedUntil] = Field(default_factory=list)
    video: SessionVideo | None = None
    inbox: list[RecordInboxItemResponse] = Field(default_factory=list)
    #: Takes with an owed segment that has not arrived and has no line: none of them, or part.
    absent_takes: list[int] = Field(default_factory=list)
    partly_absent_takes: list[int] = Field(default_factory=list)


class RemovedPerson(SessionRemovedPerson):
    """A removed person's row as the route answers it."""

    #: Their recordings still in temporary storage (guest inbox).
    inbox: NotRequired[list[RecordInboxItemResponse]]
    #: Whether the host can still refuse the audio they have not added, or has.
    audio: NotRequired[RemovedAudio | None]


class RecordSessionSummaryResponse(BaseModel):
    """One record session card in ``GET /api/record/sessions``."""

    session_id: str
    number: int | None
    planned_number: int
    name: str | None
    state: Literal["open", "ended"]
    video_status: VideoStatus
    target_kind: str | None
    takes: list[RecordSessionTakeSummaryResponse]
    participants: list[RecordSessionParticipantResponse]
    #: People the host removed, who are not in ``participants``.
    removed_people: list[RemovedPerson] = Field(default_factory=list)
    landed: bool
    ended_at: str | None


class RecordSessionsListResponse(BaseModel):
    """Wire payload for ``GET /api/record/sessions``."""

    sessions: list[RecordSessionSummaryResponse]
    inbox_other: list[RecordInboxItemResponse] = Field(default_factory=list)
    inbox_checked_at: str | None = None


class RecordRecoveryWarningResponse(BaseModel):
    """Non-blocking warning attached to a minted recovery link."""

    code: str
    message: str


class RecordRecoveryLinkPayloadResponse(BaseModel):
    """Minted or existing recovery link descriptor."""

    id: str
    token: str
    url: str
    kind: str
    role: str
    record_role: str
    session_id: str
    participant_id: str
    capabilities: list[str]
    created_at: str
    last_used_at: str
    expires_at: str | None
    revoked: bool
    usable: bool
    warnings: list[RecordRecoveryWarningResponse] | None = None


class RecordRecoveryLinkResponse(BaseModel):
    """Wire payload for ``POST /api/record/sessions/{session_id}/recovery-link``."""

    recovery_link: RecordRecoveryLinkPayloadResponse


class RecordRevokedRecoveryLinksResponse(BaseModel):
    """Wire payload for ``DELETE /api/record/sessions/{session_id}/recovery-link/{participant_id}``."""

    session_id: str
    participant_id: str
    revoked: list[str]


class RecordUploadSegmentStatusResponse(BaseModel):
    """Upload status for one keeper segment."""

    take_index: int
    participant_id: str
    segment_index: int
    acked_parts: list[int]
    file_ack: bool
    join_offset_ms: int
    landed: bool
    land_failed: bool
    expected_parts: int | None = None
    file_sha256: str | None = None
    byte_length: int | None = None
    clipping_regions: list[list[int]] | None = None
    clipping_truncated: bool | None = None
    land_conflict_reason: str | None = None


class RecordRoomToneStatusResponse(RecordUploadSegmentStatusResponse):
    """Upload status for a participant's room-tone recording."""

    kind: str


class RecordUploadStatusResponse(BaseModel):
    """Wire payload for ``GET /api/record/upload`` and ``GET /api/rec/{token}/upload``."""

    session_id: str
    segments: list[RecordUploadSegmentStatusResponse]
    room_tone_status: list[RecordRoomToneStatusResponse]
    removed_send: RecordRemovedSendResponse | None = None
    server_time_ns: int | None = None


class RecordUploadPartResponse(BaseModel):
    """Wire payload for ``POST /api/record/upload``, ``POST /api/rec/{token}/upload``, and ``POST /api/rec/{token}/upload/commit``."""

    acked: bool
    take_index: int
    participant_id: str
    segment_index: int
    part_seq: int
    file_ack: bool
    landed: bool
    land_failed: bool
    newly_acked: bool
    kind: str
    land_conflict_reason: str | None = None
    clips: list[dict[str, Any]] | None = None


class RecordUploadPresignRequest(BaseModel):
    """Request body for ``POST /api/rec/{token}/upload/presign``."""

    take_index: int = Field(ge=0)
    segment_index: int = Field(ge=0)
    part_seq: int = Field(ge=0)
    byte_length: int
    sha256: str
    kind: Literal["keeper", "room_tone"] | None = None


class RecordUploadPresignResponse(BaseModel):
    """Wire payload for ``POST /api/rec/{token}/upload/presign``."""

    mode: Literal["direct", "relay"]
    url: str | None = None
    headers: dict[str, str] | None = None
    object_key: str | None = None
    expires_at_ms: int | None = None


class RecordUploadCommitRequest(BaseModel):
    """Request body for ``POST /api/rec/{token}/upload/commit``."""

    object_key: str
    take_index: int = Field(ge=0)
    segment_index: int = Field(ge=0)
    part_seq: int = Field(ge=0)
    sha256: str = ""
    file_sha256: str | None = None
    final: bool = False
    expected_parts: int | None = Field(default=None, ge=1)
    join_offset_ms: int | None = None
    clipping: str | None = Field(default=None, max_length=CLIPPING_PARAM_MAX_CHARS)
    clipping_truncated: bool = False
    kind: Literal["keeper", "room_tone"] | None = None
    input_device: str | None = None


class RecordUploadRevokedResponse(BaseModel):
    """Wire payload for ``DELETE /api/record/upload`` and ``DELETE /api/rec/{token}/upload``."""

    revoked: Literal[True]
    kind: Literal["room_tone"]


class RecordDiscardTakeResponse(RecordLandResultSummary):
    """Wire payload for ``POST /api/record/discard-take``."""

    discarded_take: int


class RecordTrackCandidateResponse(BaseModel):
    """Candidate dialogue track for an ambiguous match."""

    track_id: str
    label: str


class RecordTrackMatchResponse(BaseModel):
    """Track-matching status for one recorded participant."""

    participant_id: str
    display_name: str
    role: str
    status: Literal["matched", "new", "ambiguous"]
    track_id: str
    track_label: str
    reason: str
    message: str
    candidates: list[RecordTrackCandidateResponse]


class RecordTracksResponse(BaseModel):
    """Wire payload for ``GET /api/record/tracks``."""

    participants: list[RecordTrackMatchResponse]


class RecordAssignTrackResponse(RecordTrackMatchResponse):
    """Wire payload for ``POST /api/record/assign-track``."""

    changed: bool
    note: str | None = None


class RecordBootstrapEpisodeResponse(BaseModel):
    """Minimal episode metadata exposed in record bootstrap."""

    name: str


class RecordBootstrapRoomCapsResponse(BaseModel):
    """Room participant capacity limits."""

    recorded_cap: int
    producer_cap: int
    live_media: Literal["mesh", "sfu"]


class RecordBootstrapBuildResponse(BaseModel):
    """Client capability flags exposed in record bootstrap."""

    capture: bool
    monitor: bool
    upload: bool


class RecordRecoveryDeclinedSpanResponse(BaseModel):
    """Recording-clock span of a take this recovery guest had declined."""

    start_ms: int
    duration_ms: int


class RecordRecoveryBootstrapTakeResponse(BaseModel):
    """Take metadata exposed to recovery guests on bootstrap."""

    take_index: int
    recording_ms: int
    stopped_wall_ms: int | None
    session_start_wall_ms: int
    pauses: list[RecordPauseEntryResponse] = Field(default_factory=list)
    excluded_segments: list[int] = Field(default_factory=list)
    owed_segments: int
    consent_lead_ms: int | None
    declined_spans: list[RecordRecoveryDeclinedSpanResponse] = Field(default_factory=list)


class RecordRecoveryInboxResponse(BaseModel):
    """Upload service a recovery page may use."""

    broker_origin: str


class IceServerResponse(BaseModel):
    """Single WebRTC ``RTCIceServer`` configuration entry."""

    urls: str | list[str]
    username: str | None = None
    credential: str | None = None


class RecordIceServersResponse(BaseModel):
    """Wire payload for ``GET /api/record/ice-servers`` and ``GET /api/rec/{token}/ice-servers``."""

    ice_servers: list[IceServerResponse]
    expires_in_ms: int | None = None
    has_turn: bool = False
    #: How the room's live media travels: browser to browser, or the host's media server.
    live_media: Literal["mesh", "sfu"] = "mesh"


class RecordBootstrapLiveResponse(BaseModel):
    """Live recording bootstrap payload for ``GET /api/rec/{token}/bootstrap``."""

    mode: Literal["record"]
    kind: str
    token: str | None
    role: str | None
    session_id: str | None
    capabilities: list[str]
    episode: RecordBootstrapEpisodeResponse
    room: RecordBootstrapRoomCapsResponse
    build: RecordBootstrapBuildResponse
    expires_at: str | None
    video_enabled: bool = False
    ice_servers: list[IceServerResponse] = Field(default_factory=list)
    ice_expires_in_ms: int | None = None


class RecordBootstrapRecoveryResponse(BaseModel):
    """Recovery-only bootstrap payload for ``GET /api/rec/{token}/bootstrap``."""

    mode: Literal["record_recovery"]
    kind: str
    token: str | None
    role: str
    session_id: str
    participant_id: str
    participant_name: str
    capabilities: list[str]
    episode: RecordBootstrapEpisodeResponse
    build: RecordBootstrapBuildResponse
    takes: list[RecordRecoveryBootstrapTakeResponse]
    uploads: RecordUploadStatusResponse
    expires_at: str | None
    inbox: RecordRecoveryInboxResponse | None = None


RecordBootstrapResponse = Annotated[
    RecordBootstrapLiveResponse | RecordBootstrapRecoveryResponse,
    Field(discriminator="mode"),
]


class DocumentFileRevisionResponse(BaseModel):
    """Project file stamp inside document sync snapshots."""

    mtime_ns: int
    size: int


class DocumentHistoryWireResponse(BaseModel):
    """History summary inside document sync snapshots."""

    cursor: int
    head_id: str
    edit_head_id: str
    can_undo: bool
    can_redo: bool
    groups: list[dict[str, Any]]
    entries: list[dict[str, Any]] | None = None
    snapshots: list[dict[str, Any]] | None = None


class DocumentResyncSnapshotResponse(BaseModel):
    """Resync marker when a snapshot could not be materialized atomically."""

    server_seq: int
    resync: Literal[True]


class DocumentCommentsSnapshotBodyResponse(BaseModel):
    """Wire payload for ``GET /api/document/comments`` when materialized."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWireResponse
    file: DocumentFileRevisionResponse | None = None
    file_before: DocumentFileRevisionResponse | None = None
    state_token: str


DocumentCommentsResponse = DocumentCommentsSnapshotBodyResponse | DocumentResyncSnapshotResponse


class DocumentFullSnapshotBodyResponse(BaseModel):
    """Full/shell document state snapshot."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWireResponse
    file: DocumentFileRevisionResponse | None = None
    file_before: DocumentFileRevisionResponse | None = None
    project: ProjectView
    state_token: str


class DocumentPatchSnapshotBodyResponse(BaseModel):
    """Projected patch document state snapshot (e.g., ``detail``)."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWireResponse
    file: DocumentFileRevisionResponse | None = None
    file_before: DocumentFileRevisionResponse | None = None
    patch: dict[str, Any]
    state_token: str


DocumentStateResponse = (
    DocumentFullSnapshotBodyResponse
    | DocumentPatchSnapshotBodyResponse
    | DocumentResyncSnapshotResponse
)


class DocumentDeltaPayloadResponse(BaseModel):
    """Projection delta operations between two document sequence numbers."""

    base_seq: int
    base_token: str
    audience: str
    projection: str
    operations: list[dict[str, Any]]


class DocumentDeltaSnapshotBodyResponse(BaseModel):
    """Delta document snapshot returned in ``POST /api/document/command``."""

    server_seq: int
    file: DocumentFileRevisionResponse | None = None
    file_before: DocumentFileRevisionResponse | None = None
    active_version_id: str | None = None
    state_token: str | None = None
    delta: DocumentDeltaPayloadResponse


DocumentCommandSnapshotResponse = (
    DocumentResyncSnapshotResponse
    | DocumentDeltaSnapshotBodyResponse
    | DocumentFullSnapshotBodyResponse
    | DocumentPatchSnapshotBodyResponse
    | DocumentCommentsSnapshotBodyResponse
)


class DocumentCommandRecordResponse(BaseModel):
    """Journaled or dry-run command record in ``POST /api/document/command``."""

    server_seq: int
    command_id: str
    client_id: str
    client_seq: int | None = None
    role: str
    type: str
    payload: dict[str, Any]
    causation_id: str | None = None
    ts_ns: int | None = None
    audit: CommandAuditWire | None = None


class DocumentReviewHeldResponse(BaseModel):
    """One held edit reported in ``ApproveEdits`` / ``RejectEdits`` replies."""

    id: str
    label: str
    reason: str
    code: str | None = None


class DocumentReviewResultResponse(BaseModel):
    """Summary of edits approved or rejected by a document command."""

    count: int
    held: list[DocumentReviewHeldResponse]
    approved_ids: list[str] | None = None
    dropped_chapter_titles: list[str] | None = None


class DocumentSplitPieceResponse(BaseModel):
    """One new right-hand clip created by ``SplitAtTime``."""

    track_id: str
    clip_id: str


class DocumentSplitOutcomeResponse(BaseModel):
    """Outcome summary attached to ``SplitAtTime`` replies."""

    kind: Literal["split", "suggested"]
    times: list[float]
    pieces: list[DocumentSplitPieceResponse] | None = None


class DocumentCommandResponse(BaseModel):
    """Wire payload for ``POST /api/document/command``."""

    ok: Literal[True]
    type: Literal["Applied"]
    plane: Literal["document"] | None = None
    command: DocumentCommandRecordResponse
    snapshot: DocumentCommandSnapshotResponse | None = None
    server_seq: int
    idempotent: bool | None = None
    dry_run: bool | None = None
    history_head_id: str | None = None
    needs_confirmation: dict[str, Any] | None = None
    restore_conflicts: list[dict[str, Any]] | None = None
    review_result: DocumentReviewResultResponse | None = None
    split_outcome: DocumentSplitOutcomeResponse | None = None
    guest_step: bool | None = None
    outcome: Literal["held"] | None = None
    proposal_ids: list[str] | None = None
    invalidated_run: dict[str, Any] | None = None


__all__ = [
    "DocumentCommandRecordResponse",
    "DocumentCommandResponse",
    "DocumentCommandSnapshotResponse",
    "DocumentCommentsResponse",
    "DocumentCommentsSnapshotBodyResponse",
    "DocumentDeltaPayloadResponse",
    "DocumentDeltaSnapshotBodyResponse",
    "DocumentFileRevisionResponse",
    "DocumentFullSnapshotBodyResponse",
    "DocumentHistoryWireResponse",
    "DocumentPatchSnapshotBodyResponse",
    "DocumentResyncSnapshotResponse",
    "DocumentReviewHeldResponse",
    "DocumentReviewResultResponse",
    "DocumentSplitOutcomeResponse",
    "DocumentSplitPieceResponse",
    "DocumentStateResponse",
    "IceServerResponse",
    "RecordAssignTrackResponse",
    "RecordBootstrapBuildResponse",
    "RecordBootstrapEpisodeResponse",
    "RecordBootstrapLiveResponse",
    "RecordBootstrapRecoveryResponse",
    "RecordBootstrapResponse",
    "RecordBootstrapRoomCapsResponse",
    "RecordDiscardTakeResponse",
    "RecordEndTargetResponse",
    "RecordIceServersResponse",
    "RecordInboxItemResponse",
    "RecordInsertTargetResponse",
    "RecordLiveCommentResponse",
    "RecordParticipantStateResponse",
    "RecordPauseEntryResponse",
    "RecordPreRollRoundResponse",
    "RecordRecoveryBootstrapTakeResponse",
    "RecordRecoveryLinkPayloadResponse",
    "RecordRecoveryLinkResponse",
    "RecordRecoveryWarningResponse",
    "RecordReplaceTargetResponse",
    "RecordRevokedRecoveryLinksResponse",
    "RecordRoomToneRoundResponse",
    "RecordRoomToneStatusResponse",
    "RecordSessionParticipantResponse",
    "RecordSessionRoomToneResponse",
    "RecordSessionSummaryResponse",
    "RecordSessionTakeSummaryResponse",
    "RecordSessionTargetResponse",
    "RecordSessionsListResponse",
    "RecordSnapshotResponse",
    "RecordStartBlockerResponse",
    "RecordStartTargetResponse",
    "RecordStateResponse",
    "RecordTakeStateResponse",
    "RecordTrackCandidateResponse",
    "RecordTrackMatchResponse",
    "RecordTracksResponse",
    "RecordUploadCommitRequest",
    "RecordUploadPartResponse",
    "RecordUploadPresignRequest",
    "RecordUploadPresignResponse",
    "RecordUploadRevokedResponse",
    "RecordUploadStatusResponse",
]
