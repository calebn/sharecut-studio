"""Typed result shapes for ``podcast_mcp.services.session_sync``."""

from collections.abc import Mapping, Sequence
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.services.session_sync.schema import CommandAuditWire

TransportRole = Literal["agent", "viewer", "cli"]
AccessKind = Literal["host", "guest", "agent"]
LinkRole = Literal["viewer", "commenter", "editor"]


class SessionAccess(TypedDict):
    kind: AccessKind
    link_role: NotRequired[LinkRole]


class SessionSeat(TypedDict):
    base: str
    n: int


CommandType = Literal[
    "SetPlayhead",
    "SetPlaying",
    "SetMode",
    "SetRegion",
    "ClearRegion",
    "SetSelection",
    "SetMuteSolo",
    "PlayOsAudio",
    "AuditionInViewer",
    "Ack",
    "PresenceHeartbeat",
    "FollowUser",
]


class SyncCommandRow(TypedDict):
    command_id: str
    client_id: str
    client_seq: int | None
    role: TransportRole
    type: CommandType
    payload: dict[str, Any]
    causation_id: str | None


class PresenceMetaDict(TypedDict):
    display_name: NotRequired[str | None]
    color_index: NotRequired[int | None]
    cursor: NotRequired[dict[str, Any] | None]
    selection: NotRequired[dict[str, Any] | None]
    editing: NotRequired[dict[str, Any] | None]
    viewport: NotRequired[dict[str, Any] | None]
    transport: NotRequired[dict[str, Any] | None]
    following: NotRequired[str | None]
    ui: NotRequired[dict[str, Any] | None]


class PresenceRowChanges(TypedDict):
    last_seen_ns: int | None
    role: NotRequired[str | None]
    label: NotRequired[str | None]
    acked_server_seq: NotRequired[int | None]
    playhead_sec: NotRequired[float | None]
    followers: NotRequired[int | None]
    access: NotRequired[SessionAccess | None]
    seat: NotRequired[SessionSeat | None]
    meta: NotRequired[Mapping[str, Any]]


class PresenceRosterEvent(TypedDict):
    type: Literal["Presence"]
    clients: Sequence[Mapping[str, Any]]
    roster_version: int
    server_time_ns: int


class PresenceDeltaEvent(TypedDict):
    type: Literal["PresenceDelta"]
    author_client_id: str
    changes: PresenceRowChanges
    roster_version: int
    server_time_ns: int


class PresenceResyncEvent(TypedDict):
    type: Literal["PresenceResync"]


class AttributionFields(TypedDict):
    last_command_id: str | None
    last_client_id: str | None
    last_role: str | None
    origin: str


class AgentAudition(TypedDict):
    """What Studio plays for an assistant until it stops; ``seq`` is its command's ``server_seq``."""

    seq: int
    track_id: str | None
    audition_mode: str


class SessionSnapshot(TypedDict):
    version: int
    server_seq: int
    updated_at_ns: int
    last_command_id: str | None
    last_client_id: str | None
    last_role: str | None
    fields: dict[str, Any]
    playhead_sec: float
    is_playing: bool
    audition_mode: str
    region: dict[str, float] | None
    source: str | None
    track_id: str | None
    query: str | None
    match_index: int | None
    selection: dict[str, Any] | None
    agent_selection_seq: int
    agent_audition: AgentAudition | None
    viewer_mute: dict[str, bool]
    solo_tracks: dict[str, bool]
    tier: str | None
    dry_run: bool
    wav: str | None
    compare_segments: list[dict[str, Any]] | None
    clients: Sequence[Mapping[str, Any]]
    origin: str


class SessionApiSnapshot(SessionSnapshot):
    available: bool
    server_time_ns: NotRequired[int]
    roster_version: NotRequired[int]


class WireSnapshot(TypedDict, total=False):
    version: int
    server_seq: int
    updated_at_ns: int
    last_command_id: str | None
    last_client_id: str | None
    last_role: str | None
    origin: str
    available: bool
    server_time_ns: int
    roster_version: int
    playhead_sec: float
    is_playing: bool
    audition_mode: str
    region: dict[str, float] | None
    source: str | None
    track_id: str | None
    query: str | None
    match_index: int | None
    selection: dict[str, Any] | None
    agent_selection_seq: int
    agent_audition: AgentAudition | None
    viewer_mute: dict[str, bool]
    solo_tracks: dict[str, bool]
    tier: str | None
    dry_run: bool
    wav: str | None
    compare_segments: list[dict[str, Any]] | None


class JournalCommandRow(TypedDict):
    server_seq: int
    command_id: str
    client_id: str
    client_seq: int
    role: str
    type: str
    payload: dict[str, Any]
    causation_id: str | None
    ts_ns: int
    audit: NotRequired[CommandAuditWire]


class SessionMeta(TypedDict):
    path: str
    mtime_ns: int
    size: int
    exists: bool
    server_seq: int


class SessionAppliedEvent(TypedDict):
    type: Literal["Applied"]
    command: JournalCommandRow
    snapshot: SessionApiSnapshot
    server_seq: int
    author_client_id: str
    roster_version: int


class WireSessionEvent(TypedDict):
    type: Literal["Applied"]
    command: JournalCommandRow
    snapshot: WireSnapshot
    server_seq: int
    author_client_id: str
    roster_version: int
    prev_seq: int


class SubmitAckResult(TypedDict):
    ok: Literal[True]
    type: Literal["Ack"]
    server_seq: int
    snapshot: SessionApiSnapshot
    command: SyncCommandRow


class SubmitPresenceResult(TypedDict):
    ok: Literal[True]
    type: Literal["Presence"]
    clients: Sequence[Mapping[str, Any]]
    server_seq: int
    server_time_ns: int
    snapshot: SessionApiSnapshot
    command: SyncCommandRow


class SubmitAppliedResult(SessionAppliedEvent):
    ok: Literal[True]
    idempotent: NotRequired[bool]


SubmitResult = SubmitAckResult | SubmitPresenceResult | SubmitAppliedResult
