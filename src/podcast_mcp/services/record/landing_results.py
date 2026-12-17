from typing import Any, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.services.record.landing_rollback import PriorRegistration


class RoomToneAsk(TypedDict):
    session_id: str
    participant_id: str
    track_id: str


class LandResult(TypedDict):
    session_id: str
    clips: list[dict[str, Any]]
    comments: list[dict[str, Any]]
    staged: list[dict[str, Any]]
    align_fallback: bool
    ingest_suggest: bool
    drift_ms: float | None
    drift: list[dict[str, Any]]
    deferred_rollbacks_pending: int | None
    room_tone_asks: list[RoomToneAsk]


class DiscardTakeResult(LandResult):
    discarded_take: int


class LandMutation(TypedDict):
    clips: list[dict[str, Any]]
    comments: list[dict[str, Any]]
    accepted: list[dict[str, Any]]
    staged: list[dict[str, Any]]
    staged_comments: NotRequired[list[dict[str, Any]]]


class DeferredLandItem(TypedDict):
    take_index: int
    participant_id: str
    segment_index: int
    file_sha256: str
    rel: str
    raw_revision: tuple[int, ...] | None
    prior: PriorRegistration
    attempts: int
