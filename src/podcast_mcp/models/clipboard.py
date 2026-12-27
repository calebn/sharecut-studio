"""The volume curves of a copied passage, which a paste lays down with its clips."""

from __future__ import annotations

from pydantic import BaseModel, Field

from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX, EnvelopePoint


class CopiedCurve(BaseModel):
    track_id: str
    points: list[EnvelopePoint] = Field(max_length=ENVELOPE_POINTS_MAX)


class CopiedLevels(BaseModel):
    """Whole curves as they were at the copy, and the second where the copied part began."""

    start: float = Field(ge=0, allow_inf_nan=False)
    curves: list[CopiedCurve]
