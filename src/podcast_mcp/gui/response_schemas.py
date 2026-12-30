"""Pydantic response schemas for Studio HTTP routes (#3123)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.models.editorial import TimelineComment
from podcast_mcp.services.collaboration import FailureKind, TunnelPhase, TunnelState
from podcast_mcp.services.document import (
    AddStatus,
    BoundaryAudition,
    BoundaryContext,
    ClipCopyProposal,
    CommentActionItemResult,
    CommentDeletedResult,
    CommentReplyResult,
    FeedView,
    KitAddStatus,
    KitEntry,
    LinkCalloutHit,
    ShowNoteBulletProposal,
)
from podcast_mcp.services.jobs import JobSnapshot
from podcast_mcp.services.record import LandConflictEntry, RoomToneAsk
from podcast_mcp.util.host_platform import MediaTools, Transcription


class TunnelStatusResponse(BaseModel):
    """Wire payload for ``GET /api/tunnel/status``."""

    model_config = ConfigDict(populate_by_name=True)

    schema_version: int = Field(alias="schema")
    phase: TunnelPhase | None = None
    state: TunnelState
    relay_host: str | None = None
    public_base_url: str | None = None
    share_count: int | None = None
    reason: str | None = None
    reason_kind: FailureKind | None = None
    reason_code: str | None = None
    limit: str | None = None
    video_budget: str | None = None
    retry_at: float | None = None
    since: float | None = None
    updated_at: float | None = None
    support_url: str | None = None


class SpeakerDoctorResponse(BaseModel):
    """Wire payload for ``GET /api/speaker/doctor``."""

    available_backends: list[str]
    recommended: str | None


class SpeakerSplitResponse(BaseModel):
    """Wire payload for ``POST /api/speaker/split``."""

    job: JobSnapshot


class SpeakerLaneMuteRegionResponse(BaseModel):
    """Mute region created or updated by a speaker-split lane move."""

    start_s: float
    end_s: float
    fade_out_ms: int
    fade_in_ms: int


class SpeakerMoveLaneSpanResponse(BaseModel):
    """Wire payload for ``POST /api/speaker/move-lane-span``."""

    from_lane: str
    to_lane: str
    source_start: float
    source_end: float
    mute_region: SpeakerLaneMuteRegionResponse
    words_moved: int
    history_head_id: str | None = None


class FeedServedResponse(BaseModel):
    """Wire payload for ``GET /api/feed``, ``POST /api/feed/edit``, and ``POST /api/feed/write``."""

    model_config = ConfigDict(populate_by_name=True)

    view: FeedView
    item_xml: str = Field(alias="itemXml")


class GroundedCopyApprovedClipResponse(BaseModel):
    """One approved social clip summary returned by ``GET /api/feed/grounded-copy``."""

    id: str
    start_sec: float
    end_sec: float
    clock: str
    title_suggestion: str | None = None
    speaker: str | None = None


class GroundedCopyListResponse(BaseModel):
    """Wire payload for ``GET /api/feed/grounded-copy``."""

    show_notes: list[ShowNoteBulletProposal]
    clip_copy: list[ClipCopyProposal]
    link_callouts_detected: list[LinkCalloutHit]
    approved_clips: list[GroundedCopyApprovedClipResponse]
    notes_pinned: bool
    intro_pinned: bool


class GroundedCopyDecideSummaryResponse(BaseModel):
    """Decision summary nested in ``POST /api/feed/grounded-copy/decide``."""

    accepted_ids: list[str]
    rejected_ids: list[str]
    notes_pinned: bool
    intro_pinned: bool
    feed_notes_html: str


class GroundedCopyDecideResponse(BaseModel):
    """Wire payload for ``POST /api/feed/grounded-copy/decide``."""

    model_config = ConfigDict(populate_by_name=True)

    decision: GroundedCopyDecideSummaryResponse
    grounded_copy: GroundedCopyListResponse = Field(alias="groundedCopy")
    feed: FeedServedResponse


class GroundedCopyCheckSummaryResponse(BaseModel):
    """Re-check summary nested in ``POST /api/feed/grounded-copy/check``."""

    show_notes: list[ShowNoteBulletProposal]
    clip_copy: list[ClipCopyProposal]
    ungrounded_count: int


class GroundedCopyCheckResponse(BaseModel):
    """Wire payload for ``POST /api/feed/grounded-copy/check``."""

    model_config = ConfigDict(populate_by_name=True)

    checked: GroundedCopyCheckSummaryResponse
    grounded_copy: GroundedCopyListResponse = Field(alias="groundedCopy")


class BootstrapWhisperModelChoiceResponse(BaseModel):
    """One selectable Whisper model entry in ``GET /api/bootstrap/status``."""

    id: str
    label: str
    size: str
    description: str
    cached: bool | None = None


class BootstrapHostResponse(BaseModel):
    """Host capability flags reported by ``GET /api/bootstrap/status``."""

    name: str
    can_spawn_processes: bool
    loopback_is_trusted: bool
    media_tools: MediaTools
    transcription: Transcription
    folder_picker: bool
    video: bool


class BootstrapVersionProblemFoundResponse(BaseModel):
    """Parsed FFmpeg/FFprobe versions when mismatched or unsupported."""

    ffmpeg: str | None = None
    ffprobe: str | None = None


class BootstrapVersionProblemResponse(BaseModel):
    """FFmpeg version mismatch or unsupported release details."""

    kind: Literal["unsupported", "mismatch"]
    found: BootstrapVersionProblemFoundResponse
    needed: str


class BootstrapFfmpegToolResponse(BaseModel):
    """FFmpeg tool readiness in ``GET /api/bootstrap/status``."""

    state: str
    source: str
    hint: str | None = None
    version_problem: BootstrapVersionProblemResponse | None = None


class BootstrapToolsResponse(BaseModel):
    """Tool readiness map in ``GET /api/bootstrap/status``."""

    ffmpeg: BootstrapFfmpegToolResponse | None = None


class BootstrapModelStatusResponse(BaseModel):
    """One model readiness record in bootstrap status and uninstall responses."""

    id: str
    state: str
    model: str | None = None
    label: str | None = None
    purpose: str | None = None
    tier: Literal["required", "recommended"] | None = None
    size: str | None = None
    size_bytes: int | None = None
    path: str | None = None
    hint: str | None = None
    bootstrap: str | None = None


class BootstrapStatusResponse(BaseModel):
    """Wire payload for ``GET /api/bootstrap/status``."""

    ready: bool
    cdn_base: bool | None = None
    whisper_model: str | None = None
    whisper_models: list[BootstrapWhisperModelChoiceResponse] | None = None
    host: BootstrapHostResponse | None = None
    tools: BootstrapToolsResponse
    models: list[BootstrapModelStatusResponse]


class BootstrapRunResponse(BaseModel):
    """Wire payload for ``POST /api/bootstrap/run``."""

    job: JobSnapshot
    adopted: bool


class BootstrapJobResponse(BaseModel):
    """Wire payload for ``POST /api/bootstrap/cancel``."""

    job: JobSnapshot


class BootstrapJobStatusResponse(BaseModel):
    """Wire payload for ``GET /api/bootstrap/status-job``."""

    job: JobSnapshot | None = None


class BootstrapUninstallModelResponse(BaseModel):
    """Wire payload for ``DELETE /api/bootstrap/models/{model_id}``."""

    ok: Literal[True]
    freed_bytes: int
    model: BootstrapModelStatusResponse


class CommentResponse(BaseModel):
    """Wire payload for ``POST /api/comments`` and ``PATCH /api/comments/{comment_id}``."""

    comment: TimelineComment


class HostShareWarningResponse(BaseModel):
    """Non-blocking warning attached to a minted share link."""

    code: str
    message: str
    origin: str | None = None
    rule: list[dict[str, Any]] | None = None


class HostShareRowResponse(BaseModel):
    """One host-presented share link row (review or record)."""

    id: str
    #: Absent, with ``url`` and ``mcp_url``, when ``link_hidden`` says why.
    token: str | None = None
    url: str | None = None
    kind: str
    role: str | None = None
    record_role: str | None = None
    session_id: str | None = None
    guest_mode: str | None = None
    docs_role: str | None = None
    mcp_url: str | None = None
    mcp_profile: str | None = None
    usable: bool
    invite_closed: bool | None = None
    revoked: bool = False
    revoked_at: str | None = None
    restorable_until: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    review_version_id: str | None = None
    review_version_label: str | None = None
    general_access: str | None = None
    require_sign_in: bool | None = None
    follow_latest: bool | None = None
    deliver_listen: bool | None = None
    minted_by: str | None = None
    link_hidden: str | None = None
    paused: bool | None = None
    paused_at: str | None = None
    tracked: bool = False
    older: bool = False
    created_at: str | None = None
    last_used_at: str | None = None
    expires_at: str | None = None
    warnings: list[HostShareWarningResponse] | None = None


class HostSharesListResponse(BaseModel):
    """Wire payload for ``GET /api/shares``."""

    shares: list[HostShareRowResponse]
    public_origin: str


class HostShareResponse(BaseModel):
    """Wire payload for ``POST /api/shares`` and ``POST /api/shares/record/{source_token}/replace``."""

    share: HostShareRowResponse


class DelegatedSharingGrantResponse(BaseModel):
    """Wire payload for one scoped delegated-sharing host approval."""

    grant_id: str
    action: str
    scope_key: str
    actor_slug: str | None = None
    granted_by: str
    granted_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_by: str | None = None
    causation_id: str | None = None
    active: bool


class DelegatedSharingApprovalsResponse(BaseModel):
    """Wire payload for ``GET /api/shares/approvals``."""

    approvals: list[DelegatedSharingGrantResponse]


class DelegatedSharingApprovalResponse(BaseModel):
    """Wire payload for ``POST /api/shares/approvals`` and revoke."""

    approval: DelegatedSharingGrantResponse


class DelegatedSharingActivityRowResponse(BaseModel):
    """Wire payload for one delegated-sharing Activity entry."""

    activity_id: int
    occurred_at: str
    action: str
    surface: str
    actor_kind: str
    actor_author: str | None = None
    outcome: str
    scope_key: str
    grant_id: str | None = None
    details: dict[str, str | int | bool | None]


class DelegatedSharingActivityResponse(BaseModel):
    """Wire payload for ``GET /api/shares/activity``."""

    activity: list[DelegatedSharingActivityRowResponse]


class NetworkViewerLaunchResponse(BaseModel):
    """Wire payload for ``POST /api/shares/network-viewer`` (applied or held)."""

    ok: bool | None = None
    url: str | None = None
    host: str | None = None
    port: int | None = None
    project_path: str | None = None
    already_running: bool | None = None
    opened_browser: bool | None = None
    pid: int | None = None
    static_built: bool | None = None
    error: str | None = None
    hint: str | None = None
    tls: bool | None = None
    tls_certfile: str | None = None
    tls_fingerprint_sha256: str | None = None
    network_url: str | None = None
    status: str | None = None
    proposal_ids: list[str] | None = None
    summary: str | None = None
    message: str | None = None
    duplicate_of: str | None = None


class RelayCapacityReportResponse(BaseModel):
    state: str
    limit: str | None = None
    share_count: int | None = None
    at_capacity: bool
    public_base_url: str | None = None
    summary: str


class LanLaunchSummaryResponse(BaseModel):
    ok: bool
    url: str
    host: str
    port: int
    already_running: bool
    tls: bool
    tls_fingerprint_sha256: str | None = None
    error: str | None = None
    hint: str | None = None


class ShareDeliveryCheckResponse(BaseModel):
    ok: bool
    delivery_ready: bool
    url: str | None = None
    scheme: str | None = None
    is_https: bool
    is_loopback: bool
    reachable: bool
    http_status: int | None = None
    code: str
    message: str
    hint: str | None = None
    relay_capacity: RelayCapacityReportResponse
    tls_fingerprint_sha256: str | None = None


class ShareDeliveryResponse(BaseModel):
    """Wire payload for ``POST /api/shares/deliver``."""

    ok: bool | None = None
    delivery_ready: bool | None = None
    url: str | None = None
    role: str | None = None
    code: str | None = None
    delivery: ShareDeliveryCheckResponse | None = None
    relay_capacity: RelayCapacityReportResponse | None = None
    share: HostShareRowResponse | None = None
    qr_text: str | None = None
    qr_svg: str | None = None
    lan_launch: LanLaunchSummaryResponse | None = None
    error: str | None = None
    hint: str | None = None
    status: str | None = None
    proposal_ids: list[str] | None = None
    summary: str | None = None
    message: str | None = None
    duplicate_of: str | None = None


class ShareQrResponse(BaseModel):
    """Wire payload for ``GET /api/shares/{share_token}/qr``."""

    token: str
    url: str | None = None
    role: str | None = None
    svg: str | None = None
    delivery: ShareDeliveryCheckResponse


class RecordInviteDeliveryResponse(BaseModel):
    """Wire payload for ``POST /api/shares/deliver-record``."""

    ok: bool | None = None
    delivery_ready: bool | None = None
    has_live_keys: bool | None = None
    reused_existing_room: bool | None = None
    session_id: str | None = None
    role: str | None = None
    url: str | None = None
    code: str | None = None
    delivery: ShareDeliveryCheckResponse | None = None
    relay_capacity: RelayCapacityReportResponse | None = None
    share: HostShareRowResponse | None = None
    qr_text: str | None = None
    qr_svg: str | None = None
    lan_launch: LanLaunchSummaryResponse | None = None
    error: str | None = None
    hint: str | None = None
    status: str | None = None
    proposal_ids: list[str] | None = None
    summary: str | None = None
    message: str | None = None
    duplicate_of: str | None = None


class HostListenUpdateResponse(BaseModel):
    """Wire payload for ``POST /api/shares/{share_token}/listen-update``."""

    share: HostShareRowResponse
    previous_version_id: str
    review_version_id: str
    restorable_until: str | None = None
    restore_ms: int | None = None
    changed: bool


class HostListenUndoResponse(BaseModel):
    """Wire payload for ``POST /api/shares/{share_token}/listen-undo``."""

    restored: bool
    token: str
    review_version_id: str
    share: HostShareRowResponse


class RecordLandResultSummary(BaseModel):
    """Landing report included when ``land_first`` lands recordings before minting."""

    session_id: str
    clips: list[dict[str, Any]]
    comments: list[dict[str, Any]]
    staged: list[dict[str, Any]]
    align_fallback: bool
    ingest_suggest: bool
    drift_ms: float | None = None
    drift: list[dict[str, Any]]
    deferred_rollbacks_pending: int | None = None
    room_tone_asks: list[RoomToneAsk] | None = None
    conflicts: list[LandConflictEntry] | None = None


class HostRecordRoomPayload(BaseModel):
    """Minted live recording room payload."""

    session_id: str
    guest: HostShareRowResponse
    producer: HostShareRowResponse
    unlanded_take: bool
    unlanded_takes: int
    unlanded_saving: int
    unlanded_stalled: int
    land_first_possible: bool
    landed_first: RecordLandResultSummary | None = None
    left_behind: int | None = None
    left_behind_message: str | None = None
    warning: str | None = None


class HostRecordRoomResponse(BaseModel):
    """Wire payload for ``POST /api/shares/record``."""

    room: HostRecordRoomPayload


class KitSummaryRowResponse(BaseModel):
    """Healthy or unusable kit row in ``GET /api/kits``."""

    id: str
    name: str
    version: int
    versions: list[int]
    entries: int
    edit_entries: list[KitEntry]
    content_sha256: str
    missing: int
    usable: bool
    problem: str | None = None


class DamagedKitRowResponse(BaseModel):
    """Unreadable kit row in ``GET /api/kits``."""

    id: str
    damaged: Literal[True]
    version: int
    usable: Literal[False]
    problem: str
    code: str


class DeliverOutputRowResponse(BaseModel):
    """One output row in ``GET /api/deliver/status``."""

    id: str
    title: str
    need: str
    state: str
    status: str
    skipped: bool = False
    holds_nothing: bool | None = None


class DeliverStatusResponse(BaseModel):
    """Wire payload for ``GET /api/deliver/status``."""

    rows: list[DeliverOutputRowResponse]
    deliver_skip: list[str]
    next: str | None = None


KitListRowResponse = KitSummaryRowResponse | DamagedKitRowResponse


class KitAddResultResponse(BaseModel):
    """Outcome of saving or importing a show kit."""

    status: KitAddStatus
    id: str
    version: int


class KitApplyEntryResponse(BaseModel):
    """One applied segment entry in ``POST /api/kits/apply``."""

    position: int
    note: str | None = None
    dry_run: bool
    segment_id: str
    segment_version: int
    at: float
    duration_sec: float
    placement: Literal["ripple", "own_lane"] | None = None
    operation: Literal["insert_segment"]
    affected_tracks: list[str]
    clip_count: int
    timeline_duration_sec: float | None = None
    tracks: dict[str, str]
    chapter_skipped: str | None = None
    chapter_added: str | None = None
    history_head_id: str | None = None


class KitApplyResponse(BaseModel):
    """Wire payload for ``POST /api/kits/apply``."""

    kit_id: str
    kit_version: int
    timeline_duration_before_sec: float
    timeline_duration_after_sec: float
    dry_run: bool
    entries: list[KitApplyEntryResponse]
    undo_steps: int | None = None
    plan_token: str | None = None


class KitImportCountsResponse(BaseModel):
    """Per-outcome segment counts in ``POST /api/kits/import/preview``."""

    added: int
    new_version: int
    unchanged: int


class KitImportPreviewEntryResponse(BaseModel):
    """One entry preview in ``POST /api/kits/import/preview``."""

    position: int
    segment_id: str
    name: str
    kind: str
    duration_sec: float
    at: float | Literal["start", "end"]
    note: str | None = None
    outcome: AddStatus
    version: int


class KitImportPreviewResponse(BaseModel):
    """Wire payload for ``POST /api/kits/import/preview``."""

    token: str
    name: str
    kit_id: str
    outcome: KitAddStatus
    version: int
    entry_count: int
    counts: KitImportCountsResponse
    entries: list[KitImportPreviewEntryResponse]


class SegmentAddResultResponse(BaseModel):
    """Outcome of adding a segment during kit import."""

    status: AddStatus
    id: str
    version: int


class KitImportCommitResponse(BaseModel):
    """Wire payload for ``POST /api/kits/import``."""

    kit: KitAddResultResponse
    segments: list[SegmentAddResultResponse]


class KitImportCancelResponse(BaseModel):
    """Wire payload for ``DELETE /api/kits/import/{staged_id}``."""

    cancelled: str


__all__ = [
    "BootstrapFfmpegToolResponse",
    "BootstrapHostResponse",
    "BootstrapJobResponse",
    "BootstrapJobStatusResponse",
    "BootstrapModelStatusResponse",
    "BootstrapRunResponse",
    "BootstrapStatusResponse",
    "BootstrapToolsResponse",
    "BootstrapUninstallModelResponse",
    "BootstrapVersionProblemFoundResponse",
    "BootstrapVersionProblemResponse",
    "BootstrapWhisperModelChoiceResponse",
    "BoundaryAudition",
    "BoundaryContext",
    "CommentActionItemResult",
    "CommentDeletedResult",
    "CommentReplyResult",
    "CommentResponse",
    "DamagedKitRowResponse",
    "DeliverOutputRowResponse",
    "DeliverStatusResponse",
    "FeedServedResponse",
    "GroundedCopyApprovedClipResponse",
    "GroundedCopyCheckResponse",
    "GroundedCopyCheckSummaryResponse",
    "GroundedCopyDecideResponse",
    "GroundedCopyDecideSummaryResponse",
    "GroundedCopyListResponse",
    "HostRecordRoomPayload",
    "HostRecordRoomResponse",
    "HostShareResponse",
    "HostShareRowResponse",
    "HostShareWarningResponse",
    "HostSharesListResponse",
    "KitAddResultResponse",
    "KitApplyEntryResponse",
    "KitApplyResponse",
    "KitImportCancelResponse",
    "KitImportCommitResponse",
    "KitImportCountsResponse",
    "KitImportPreviewEntryResponse",
    "KitImportPreviewResponse",
    "KitListRowResponse",
    "KitSummaryRowResponse",
    "LanLaunchSummaryResponse",
    "NetworkViewerLaunchResponse",
    "RecordInviteDeliveryResponse",
    "RecordLandResultSummary",
    "RelayCapacityReportResponse",
    "SegmentAddResultResponse",
    "ShareDeliveryCheckResponse",
    "ShareDeliveryResponse",
    "ShareQrResponse",
    "SpeakerDoctorResponse",
    "SpeakerLaneMuteRegionResponse",
    "SpeakerMoveLaneSpanResponse",
    "SpeakerSplitResponse",
    "TunnelStatusResponse",
]
