"""Wire shape of a removed guest's open send (``removed_send`` in the upload status reply)."""

from __future__ import annotations

from pydantic import BaseModel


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


class RecordRemovedSendResponse(BaseModel):
    """A removed guest's open send of what was recorded before the removal."""

    expires_wall_ms: int
    takes: list[RecordRemovedSendTakeResponse]
    discarded_takes: list[int]
