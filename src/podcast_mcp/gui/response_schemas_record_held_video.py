"""Wire shapes of the host's actions on camera video the project does not use."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class RecordVideoAddedSegmentResponse(BaseModel):
    take_index: int
    segment_index: int
    result: Literal["added", "waiting", "failed"]
    reason: str | None


class RecordVideoAddResponse(BaseModel):
    """Wire payload for ``POST /api/record/sessions/{session_id}/video/add``."""

    segments: list[RecordVideoAddedSegmentResponse]


class RecordVideoDeletedSegmentResponse(BaseModel):
    take_index: int
    segment_index: int
    deleted: bool


class RecordVideoDeleteResponse(BaseModel):
    """Wire payload for ``POST /api/record/sessions/{session_id}/video/delete``."""

    segments: list[RecordVideoDeletedSegmentResponse]


class RecordVideoRevealResponse(BaseModel):
    """Wire payload for ``POST /api/record/sessions/{session_id}/video/reveal``."""

    revealed: bool
