from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.services.record.state import PauseReason, RecordState, StartBlocker


class RecordSnapshotComment(TypedDict):
    id: str
    take_index: int
    recording_ms: int
    pressed_wall_ms: int
    created_ns: int
    author: str
    body: str
    landed: bool
    visibility: Literal["everyone", "hosts"] | None


class RecordSnapshotWire(TypedDict):
    version: int
    session_id: str
    state: RecordState
    take_index: int
    takes: list[dict[str, Any]]
    participants: list[dict[str, Any]]
    caps: dict[str, int]
    host_offline_since_wall_ms: int | None
    host_last_beat_wall_ms: int | None
    pause_reason: PauseReason | None
    host_offline_gap_ms: int | None
    room_tone: dict[str, Any] | None
    target: dict[str, Any]
    guests_see_notes: bool
    pre_roll: dict[str, Any] | None
    pre_roll_enabled: bool
    video_enabled: bool
    recording_ms: int
    countdown_left_ms: int
    pre_roll_left_ms: int
    start_blockers: list[StartBlocker]
    server_time_ns: int
    watchers: int
    timeline_start_sec: float | None
    comments: list[RecordSnapshotComment]
