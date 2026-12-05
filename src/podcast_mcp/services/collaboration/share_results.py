"""Typed result shapes for ``podcast_mcp.services.collaboration``."""

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict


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


class ReviewActiveResult(TypedDict):
    active_version_id: str | None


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


class RecordBootstrapBuild(TypedDict):
    capture: bool
    monitor: bool
    upload: bool


class RecordRecoveryBootstrapTake(TypedDict):
    take_index: int
    recording_ms: int
    stopped_wall_ms: int | None
    owed_segments: int


class RecordRecoveryUploadStatus(TypedDict):
    session_id: str
    segments: list[dict[str, Any]]
    room_tone_status: list[dict[str, Any]]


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


RecordBootstrapPayload = RecordBootstrapLivePayload | RecordBootstrapRecoveryPayload
