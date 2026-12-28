from __future__ import annotations

from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.services.record.landing_results import RoomToneAsk

RecoveryStatus = Literal[
    "incomplete", "sending", "received", "needs_attention", "not_recorded", "undone"
]
LandConflictMode = Literal["skip", "add", "replace"]

CONFLICT_PARTIAL_ALREADY_PLACED = "partial_already_placed"
CONFLICT_SUGGESTION_CLOSED = "suggestion_closed"


class RecoveryLinkSummary(TypedDict):
    id: str
    token: str
    url: str
    expires_at: str | None


class LandConflictEntry(TypedDict):
    take_index: int
    participant_id: str
    segment_index: int
    reason: str


class SessionLandResult(TypedDict):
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
    conflicts: list[LandConflictEntry]
