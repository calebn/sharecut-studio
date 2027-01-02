"""Wire shapes around a removed guest: their open send, and the host's refusal of their audio."""

from __future__ import annotations

from pydantic import BaseModel

from podcast_mcp.services.record import RemovedTakeTiming


class RecordRemovedSendPauseResponse(BaseModel):
    """A finished pause: where it falls on the recording clock, and how long it lasted."""

    at_ms: int
    length_ms: int


class RecordRemovedSendTakeResponse(BaseModel):
    """How much of one take a removed guest may still send."""

    take_index: int
    limit_ms: int
    total_ms: int
    cut_running: bool
    pauses: list[RecordRemovedSendPauseResponse]
    timing: RemovedTakeTiming | None = None


class RecordRemovedSendResponse(BaseModel):
    """A removed guest's open send of what was recorded before the removal."""

    expires_wall_ms: int
    takes: list[RecordRemovedSendTakeResponse]
    discarded_takes: list[int]


class RecordRefuseRemovedAudioResponse(BaseModel):
    """Wire payload for ``POST /api/record/sessions/{session_id}/refuse-removed-audio``."""

    session_id: str
    participant_id: str
    refused: bool
