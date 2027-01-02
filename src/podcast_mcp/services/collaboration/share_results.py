"""Typed result shapes for ``podcast_mcp.services.collaboration``."""

from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.engines.audio_basis_diff import ChangedBand
from podcast_mcp.services.collaboration.ice_config import IceServerDict
from podcast_mcp.services.share_auth import ShareInviteRecord


class TunnelStatusRecord(TypedDict):
    schema: int
    phase: str | None
    state: str
    relay_host: str | None
    public_base_url: str | None
    share_count: int | None
    reason: str | None
    reason_kind: str | None
    reason_code: NotRequired[str | None]
    limit: NotRequired[str | None]
    video_budget: NotRequired[str | None]
    retry_at: float | None
    since: float | None
    updated_at: float | None


class ShareRegistryRow(TypedDict):
    token: str
    id: str | None
    project_workspace: str
    review_version_id: str
    created_at: str
    last_used_at: str
    expires_at: str | None
    capabilities: list[str]
    kind: str
    role: str | None
    session_id: str | None
    revoked: bool
    participant_id: NotRequired[str | None]
    general_access: NotRequired[str]
    require_sign_in: NotRequired[bool]
    follow_latest: NotRequired[bool]
    mcp_profile: NotRequired[str]
    deliver_listen: NotRequired[bool]
    paused: NotRequired[bool]
    paused_at: NotRequired[str | None]
    minted_by: NotRequired[str]


class ReviewActiveResult(TypedDict):
    active_version_id: str | None


class ReviewVersionRef(TypedDict):
    id: str
    label: str


class ReviewVersionPlan(TypedDict):
    version_id: str | None
    active_version_id: str | None
    plays_now: ReviewVersionRef | None
    plays_after: ReviewVersionRef | None


class ReviewVersionResult(TypedDict):
    id: str
    label: str
    created_at: str
    audio_relpath: str
    duration_sec: float | None
    sha256: str | None
    source: str | None
    mp3_relpath: str | None
    object_store_key: str | None
    object_store_uploaded_at: str | None


class ReviewVersionView(ReviewVersionResult):
    active: bool
    audio_path: str


class RecordBootstrapEpisode(TypedDict):
    name: str


class RecordBootstrapRoomCaps(TypedDict):
    recorded_cap: int
    producer_cap: int
    # "sfu": live audio and video go through the host's media server (#6557).
    live_media: Literal["mesh", "sfu"]


class RecordBootstrapBuild(TypedDict):
    capture: bool
    monitor: bool
    upload: bool


class RecordRecoveryDeclinedSpan(TypedDict):
    start_ms: int
    duration_ms: int


class RecordRecoveryBootstrapTake(TypedDict):
    take_index: int
    recording_ms: int
    stopped_wall_ms: int | None
    session_start_wall_ms: int
    pauses: list[dict[str, Any]]
    excluded_segments: list[int]
    owed_segments: int
    consent_lead_ms: int | None
    declined_spans: list[RecordRecoveryDeclinedSpan]


class RecordRecoveryUploadStatus(TypedDict):
    session_id: str
    segments: list[dict[str, Any]]
    room_tone_status: list[dict[str, Any]]


class RecordRecoveryInbox(TypedDict):
    broker_origin: str


class RecordBootstrapLivePayload(TypedDict):
    mode: Literal["record"]
    kind: str
    token: str | None
    role: str | None
    session_id: str | None
    capabilities: list[str]
    episode: RecordBootstrapEpisode
    room: RecordBootstrapRoomCaps
    build: RecordBootstrapBuild
    expires_at: str | None
    video_enabled: bool
    ice_servers: list[IceServerDict]
    ice_expires_in_ms: int | None


class RecordBootstrapRecoveryPayload(TypedDict):
    mode: Literal["record_recovery"]
    kind: str
    token: str | None
    role: str
    session_id: str
    participant_id: str
    participant_name: str
    capabilities: list[str]
    episode: RecordBootstrapEpisode
    build: RecordBootstrapBuild
    takes: list[RecordRecoveryBootstrapTake]
    uploads: RecordRecoveryUploadStatus
    expires_at: str | None
    inbox: NotRequired[RecordRecoveryInbox]


RecordBootstrapPayload = RecordBootstrapLivePayload | RecordBootstrapRecoveryPayload


class ShareWarning(TypedDict):
    code: str
    message: str
    origin: NotRequired[str]
    rule: NotRequired[list[dict[str, Any]]]


class PresentedShare(TypedDict):
    url: str | None
    kind: str
    record_role: str | None
    session_id: str | None
    guest_mode: str | None
    docs_role: str | None
    mcp_url: str | None
    usable: bool
    invite_closed: bool | None
    id: NotRequired[str | None]
    token: NotRequired[str]
    review_version_id: NotRequired[str | None]
    review_version_label: NotRequired[str]
    created_at: NotRequired[str]
    last_used_at: NotRequired[str]
    expires_at: NotRequired[str | None]
    capabilities: NotRequired[list[str]]
    role: NotRequired[str | None]
    revoked: NotRequired[bool]
    revoked_at: NotRequired[str | None]
    restorable_until: NotRequired[str | None]
    participant_id: NotRequired[str | None]
    general_access: NotRequired[str]
    require_sign_in: NotRequired[bool]
    follow_latest: NotRequired[bool]
    mcp_profile: NotRequired[str]
    deliver_listen: NotRequired[bool]
    paused: NotRequired[bool]
    paused_at: NotRequired[str | None]
    tracked: NotRequired[bool]
    older: NotRequired[bool]
    warnings: NotRequired[list[ShareWarning]]
    minted_by: NotRequired[str]
    link_hidden: NotRequired[str]


class RecordRoomCreated(TypedDict):
    session_id: str
    guest: PresentedShare
    producer: PresentedShare
    unlanded_take: bool
    unlanded_takes: int
    unlanded_saving: int
    unlanded_stalled: int
    land_first_possible: bool
    landed_first: NotRequired[Mapping[str, Any]]
    left_behind: NotRequired[int]
    left_behind_message: NotRequired[str]
    warning: NotRequired[str]
    live_keys_note: NotRequired[str]


class RevokedRoom(TypedDict):
    session_id: str
    revoked: list[str]
    restorable_until: NotRequired[str]
    not_restorable: NotRequired[int]


class RevokedShare(TypedDict):
    revoked: bool
    token: str
    restorable_until: NotRequired[str]


class GuestFileSignature(TypedDict):
    mtime_ns: int
    size: int


class ShareDawMeta(GuestFileSignature):
    server_seq: NotRequired[int]


class GuestHistoryState(TypedDict):
    cursor: int
    can_undo: bool
    can_redo: bool
    entries: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    head_id: str | None
    edit_head_id: NotRequired[str]


class GuestReviewMeta(TypedDict):
    name: str | None


class GuestNewerVersion(TypedDict):
    id: str
    label: str


class GuestReviewVersion(TypedDict):
    id: str
    label: str
    created_at: str
    audio_relpath: str
    duration_sec: float | None
    sha256: str | None
    source: str | None
    mp3_relpath: str | None


class GuestLiveApprovalResult(TypedDict):
    status: Literal["none", "approved", "changed_since_approved"]
    can_approve: bool
    reviewer_role: str
    reviewer_label: str | None
    approved_edit_head_id: str | None
    approved_at: str | None
    current_edit_head_id: str
    pinned: bool
    version_id: str | None
    version_label: str | None
    changed_bands: list[ChangedBand]


class ShareProjectView(TypedDict):
    mode: Literal["review"]
    guest_mode: str
    reads_transcript_words: bool
    video_enabled: bool
    token: str
    author: str
    meta: GuestReviewMeta
    timeline_duration_sec: float
    review_version: GuestReviewVersion
    frozen_review_view: bool
    link_follows_latest: bool
    sharing_paused: NotRequired[bool]
    paused_at: NotRequired[str | None]
    newer_version: GuestNewerVersion | None
    comments: list[dict[str, Any]]
    tracks: list[dict[str, Any]]
    capabilities: list[str]
    live_approval: NotRequired[GuestLiveApprovalResult | None]
    review_picture: NotRequired[Mapping[str, Any]]


class SharePendingPreviewInfo(TypedDict):
    audio_path: str
    edit_id: str
    mode: str
    pad_sec: float
    play_start: float
    play_end: float
    start_sec: float
    end_sec: float
    timeline_start: float
    timeline_end: float
    suggest_reason: str | None
    note: str
    wave_path: NotRequired[str]
    spec_path: NotRequired[str]


class PresentedShareWithInvites(PresentedShare):
    invites: NotRequired[list[ShareInviteRecord]]


class ShareInviteRevoked(TypedDict):
    revoked: Literal[True]
    token: str
    email: str
