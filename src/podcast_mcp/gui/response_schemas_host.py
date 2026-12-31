"""Pydantic response schemas for Studio host auth, session, project, media, and suggestion routes (#3123)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.services.app import RecentCard
from podcast_mcp.services.document import (
    ProsodyOverlayReport,
    SelectTakeWire,
    SessionTakesWire,
    WarmPreviewResult,
)
from podcast_mcp.services.media import (
    UploadChunkDone,
    UploadChunkPending,
    UploadChunkStaged,
)


class AuthOAuthProvidersResponse(BaseModel):
    """Configured OAuth provider availability map."""

    google: bool
    github: bool


class AuthProvidersResponse(BaseModel):
    """Wire payload for ``GET /auth/providers``."""

    providers: AuthOAuthProvidersResponse
    password: bool
    magic_link: bool
    passkeys: bool
    note: str


class AuthUserResponse(BaseModel):
    """Sanitized share-identity user record."""

    id: str
    email: str
    email_verified: bool
    display_name: str | None
    has_password: bool
    google_sub: str | None
    github_sub: str | None
    created_at: str


class AuthMeResponse(BaseModel):
    """Wire payload for ``GET /auth/me``."""

    user: AuthUserResponse


class AuthLogoutResponse(BaseModel):
    """Wire payload for ``POST /auth/logout``."""

    ok: Literal[True]


class AuthSessionResponse(BaseModel):
    """Wire payload for password register/login and passkey login finish."""

    user: AuthUserResponse
    session: str


class AuthMagicLinkResponse(BaseModel):
    """Wire payload for ``POST /auth/magic-link``."""

    ok: Literal[True]
    email: str
    dev_link: str | None


class PasskeyRelyingPartyResponse(BaseModel):
    """WebAuthn Relying Party descriptor."""

    name: str
    id: str


class PasskeyUserEntityResponse(BaseModel):
    """WebAuthn user entity descriptor."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    display_name: str = Field(alias="displayName")


class PasskeyPubKeyCredParamResponse(BaseModel):
    """WebAuthn public key credential parameter."""

    type: str
    alg: int


class PasskeyCredentialDescriptorResponse(BaseModel):
    """WebAuthn credential descriptor."""

    type: str
    id: str


class PasskeyAuthenticatorSelectionResponse(BaseModel):
    """WebAuthn authenticator selection criteria."""

    model_config = ConfigDict(populate_by_name=True)

    resident_key: str = Field(alias="residentKey")
    user_verification: str = Field(alias="userVerification")


class PasskeyRegisterPublicKeyResponse(BaseModel):
    """WebAuthn ``publicKey`` creation options."""

    model_config = ConfigDict(populate_by_name=True)

    challenge: str
    rp: PasskeyRelyingPartyResponse
    user: PasskeyUserEntityResponse
    pub_key_cred_params: list[PasskeyPubKeyCredParamResponse] = Field(alias="pubKeyCredParams")
    exclude_credentials: list[PasskeyCredentialDescriptorResponse] = Field(
        alias="excludeCredentials"
    )
    authenticator_selection: PasskeyAuthenticatorSelectionResponse = Field(
        alias="authenticatorSelection"
    )
    timeout: int


class PasskeyRegisterBeginResponse(BaseModel):
    """Wire payload for ``POST /auth/passkey/register/begin``."""

    model_config = ConfigDict(populate_by_name=True)

    public_key: PasskeyRegisterPublicKeyResponse = Field(alias="publicKey")


class PasskeyRegisterFinishResponse(BaseModel):
    """Wire payload for ``POST /auth/passkey/register/finish``."""

    ok: Literal[True]
    credential_id: str


class PasskeyLoginPublicKeyResponse(BaseModel):
    """WebAuthn ``publicKey`` request options."""

    model_config = ConfigDict(populate_by_name=True)

    challenge: str
    rp_id: str = Field(alias="rpId")
    allow_credentials: list[PasskeyCredentialDescriptorResponse] = Field(alias="allowCredentials")
    user_verification: str = Field(alias="userVerification")
    timeout: int


class PasskeyLoginBeginResponse(BaseModel):
    """Wire payload for ``POST /auth/passkey/login/begin``."""

    model_config = ConfigDict(populate_by_name=True)

    public_key: PasskeyLoginPublicKeyResponse = Field(alias="publicKey")


class AgentCredentialResponse(BaseModel):
    """Wire payload for ``POST /auth/agent-credential``."""

    token: str
    share_token: str
    role: str
    authorization: str
    note: str


class AuthLoginPathsResponse(BaseModel):
    """Auth route paths advertised by ``GET /auth/login``."""

    google: str
    github: str
    password: str
    magic_link: str
    passkey: str


class AuthLoginOptionsResponse(BaseModel):
    """Wire payload for ``GET /auth/login``."""

    providers: AuthOAuthProvidersResponse
    paths: AuthLoginPathsResponse


class SessionMetaResponse(BaseModel):
    """Wire payload for ``GET /api/session/meta``."""

    path: str
    mtime_ns: int
    size: int
    exists: bool
    server_seq: int


class SessionFieldAttributionResponse(BaseModel):
    """Per-field LWW attribution record inside ``SessionStateResponse.fields``."""

    value: Any
    server_seq: int
    client_id: str


class SessionRegionResponse(BaseModel):
    """Timeline playback region inside ``SessionStateResponse``."""

    start_sec: float
    end_sec: float


class SessionAccessResponse(BaseModel):
    kind: Literal["host", "guest", "agent"]
    link_role: Literal["viewer", "commenter", "editor"] | None = None


class SessionSeatResponse(BaseModel):
    base: str
    n: int


class SessionClientResponse(BaseModel):
    """Connected session client presence record."""

    client_id: str
    role: str
    label: str | None
    acked_server_seq: int
    last_seen_ns: int
    playhead_sec: float | None
    meta: dict[str, Any] | None
    followers: int
    access: SessionAccessResponse | None = None
    seat: SessionSeatResponse | None = None


class AgentAuditionResponse(BaseModel):
    seq: int
    track_id: str | None
    audition_mode: str


class SessionStateResponse(BaseModel):
    """Wire payload for ``GET /api/session/state``, ``POST /api/session/state``, and embedded snapshots."""

    version: int
    server_seq: int
    updated_at_ns: int
    last_command_id: str | None
    last_client_id: str | None
    last_role: str | None
    fields: dict[str, SessionFieldAttributionResponse]
    playhead_sec: float
    is_playing: bool
    audition_mode: str
    region: SessionRegionResponse | None
    source: str | None
    track_id: str | None
    query: str | None
    match_index: int | None
    selection: dict[str, Any] | None
    agent_selection_seq: int
    agent_audition: AgentAuditionResponse | None = None
    viewer_mute: dict[str, bool]
    solo_tracks: dict[str, bool]
    tier: str | None
    dry_run: bool
    wav: str | None
    compare_segments: list[dict[str, Any]] | None
    clients: list[SessionClientResponse]
    origin: str
    available: bool
    server_time_ns: int | None = None
    roster_version: int | None = None


class SessionCommandEchoResponse(BaseModel):
    """Ephemeral command descriptor returned in ``Ack`` and ``Presence`` replies."""

    command_id: str
    client_id: str
    client_seq: int | None
    role: str
    type: str
    payload: dict[str, Any]
    causation_id: str | None


class SessionCommandRowResponse(SessionCommandEchoResponse):
    """Journaled command row returned in ``Applied`` replies."""

    server_seq: int
    ts_ns: int


class SessionCommandAckResponse(BaseModel):
    """``Ack`` reply from ``POST /api/session/command``."""

    ok: Literal[True]
    type: Literal["Ack"]
    server_seq: int
    snapshot: SessionStateResponse
    command: SessionCommandEchoResponse


class SessionCommandPresenceResponse(BaseModel):
    """``Presence`` reply from ``POST /api/session/command``."""

    ok: Literal[True]
    type: Literal["Presence"]
    clients: list[SessionClientResponse]
    server_seq: int
    server_time_ns: int
    snapshot: SessionStateResponse
    command: SessionCommandEchoResponse


class SessionCommandAppliedResponse(BaseModel):
    """``Applied`` reply from ``POST /api/session/command``."""

    ok: Literal[True]
    type: Literal["Applied"]
    idempotent: bool | None = None
    command: SessionCommandRowResponse
    snapshot: SessionStateResponse
    server_seq: int
    author_client_id: str
    roster_version: int


SessionCommandResponse = (
    SessionCommandAckResponse | SessionCommandPresenceResponse | SessionCommandAppliedResponse
)
MediaUploadResponse = UploadChunkDone | UploadChunkStaged | UploadChunkPending


class MediaUploadCancelResponse(BaseModel):
    """Wire payload for ``DELETE /api/media/upload/{batch_id}`` and guest equivalent."""

    cancelled: bool
    batch_id: str


class ProjectPathNameResponse(BaseModel):
    """Wire payload for ``POST /api/project/create``, ``POST /api/project/open``, and ``POST /api/projects/recent/duplicate``."""

    project_path: str
    name: str


class ProjectPickSelectedResponse(BaseModel):
    """Selected project path from ``POST /api/project/pick``."""

    project_path: str


class FolderPickSelectedResponse(BaseModel):
    """Selected folder path from ``POST /api/project/pick-folder``."""

    folder: str


class ProjectPickCancelledResponse(BaseModel):
    """Cancelled OS dialog outcome."""

    cancelled: Literal[True]
    detail: str | None = None


class ProjectPickUnavailableResponse(BaseModel):
    """Unavailable OS dialog outcome."""

    unavailable: Literal[True]
    detail: str | None = None


ProjectPickResponse = (
    ProjectPickSelectedResponse | ProjectPickCancelledResponse | ProjectPickUnavailableResponse
)
FolderPickResponse = (
    FolderPickSelectedResponse | ProjectPickCancelledResponse | ProjectPickUnavailableResponse
)


class ProjectCloseResponse(BaseModel):
    """Wire payload for ``POST /api/project/close``."""

    ok: Literal[True]


class RecentProjectsResponse(BaseModel):
    """Wire payload for ``GET /api/projects/recent``."""

    projects: list[RecentCard]


class RecentProjectForgetResponse(BaseModel):
    """Wire payload for ``DELETE /api/projects/recent``."""

    removed: bool


class ProjectRevealResponse(BaseModel):
    """Wire payload for ``POST /api/project/reveal`` and ``POST /api/projects/recent/reveal``."""

    revealed: bool


class OtherVersionResponse(BaseModel):
    """One row of ``GET /api/project/other-versions``."""

    name: str
    saved_at: str


class DamagedFileResponse(BaseModel):
    """Wire payload for ``GET /api/project/damaged-file``."""

    #: When the step was made that the file can go back to; ``None`` when none can be read.
    restorable_at: str | None


class RestoredFileResponse(BaseModel):
    """Wire payload for ``POST /api/project/restore-file``."""

    made_at: str
    kept_as: str
    needs_sync: bool


class ProjectMoveResponse(BaseModel):
    """Wire payload for ``POST /api/project/move``."""

    project_path: str
    previous_path: str


class ProjectMetaResponse(BaseModel):
    """Wire payload for ``GET /api/project/meta``."""

    path: str
    mtime_ns: int
    size: int
    server_seq: int | None = None


class SessionHearPublicCurrentSideResponse(BaseModel):
    """Public ``current`` window in ``GET /api/session-suggestion/hear`` (excludes ``wav``)."""

    start_s: float
    end_s: float


class SessionHearPublicSuggestedSideResponse(BaseModel):
    """Public ``suggested`` window in ``GET /api/session-suggestion/hear`` (excludes ``wav``)."""

    start_s: float
    end_s: float
    delta_s: float


class SessionHearPublicResponse(BaseModel):
    """Wire payload for ``GET /api/session-suggestion/hear`` (excludes ``wav`` and ``player``)."""

    suggestion_id: str
    kind: str
    mode: Literal["current", "suggested", "ab"]
    take_index: int | None
    pad_sec: float
    current: SessionHearPublicCurrentSideResponse | None
    suggested: SessionHearPublicSuggestedSideResponse | None
    delta_s: float | None
    removed_s: float | None
    span_s: float | None
    speech: dict[str, Any] | None
    speech_message: str | None


__all__ = [
    "AgentCredentialResponse",
    "AuthLoginOptionsResponse",
    "AuthLoginPathsResponse",
    "AuthLogoutResponse",
    "AuthMagicLinkResponse",
    "AuthMeResponse",
    "AuthOAuthProvidersResponse",
    "AuthProvidersResponse",
    "AuthSessionResponse",
    "AuthUserResponse",
    "FolderPickResponse",
    "FolderPickSelectedResponse",
    "MediaUploadCancelResponse",
    "MediaUploadResponse",
    "PasskeyAuthenticatorSelectionResponse",
    "PasskeyCredentialDescriptorResponse",
    "PasskeyLoginBeginResponse",
    "PasskeyLoginPublicKeyResponse",
    "PasskeyPubKeyCredParamResponse",
    "PasskeyRegisterBeginResponse",
    "PasskeyRegisterFinishResponse",
    "PasskeyRegisterPublicKeyResponse",
    "PasskeyRelyingPartyResponse",
    "PasskeyUserEntityResponse",
    "ProjectCloseResponse",
    "ProjectMetaResponse",
    "ProjectMoveResponse",
    "ProjectPathNameResponse",
    "ProjectPickCancelledResponse",
    "ProjectPickResponse",
    "ProjectPickSelectedResponse",
    "ProjectPickUnavailableResponse",
    "ProjectRevealResponse",
    "ProsodyOverlayReport",
    "RecentProjectForgetResponse",
    "RecentProjectsResponse",
    "SelectTakeWire",
    "SessionAccessResponse",
    "SessionClientResponse",
    "SessionCommandAckResponse",
    "SessionCommandAppliedResponse",
    "SessionCommandEchoResponse",
    "SessionCommandPresenceResponse",
    "SessionCommandResponse",
    "SessionCommandRowResponse",
    "SessionFieldAttributionResponse",
    "SessionHearPublicCurrentSideResponse",
    "SessionHearPublicResponse",
    "SessionHearPublicSuggestedSideResponse",
    "SessionMetaResponse",
    "SessionRegionResponse",
    "SessionSeatResponse",
    "SessionStateResponse",
    "SessionTakesWire",
    "WarmPreviewResult",
]
