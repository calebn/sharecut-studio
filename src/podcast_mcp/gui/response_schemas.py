"""Pydantic response schemas for Studio HTTP routes (#3123)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.services.collaboration import FailureKind, TunnelPhase, TunnelState
from podcast_mcp.services.document import BoundaryAudition, BoundaryContext
from podcast_mcp.services.jobs import JobSnapshot


class TunnelStatusResponse(BaseModel):
    """Wire payload for ``GET /api/tunnel/status``."""

    model_config = ConfigDict(populate_by_name=True)

    schema_version: int = Field(alias="schema")
    phase: TunnelPhase | None = None
    state: TunnelState
    relay_host: str | None = None
    public_base_url: str | None = None
    share_count: int | None = None
    reason: str | None = None
    reason_kind: FailureKind | None = None
    reason_code: str | None = None
    limit: str | None = None
    retry_at: float | None = None
    since: float | None = None
    updated_at: float | None = None
    support_url: str | None = None


class SpeakerDoctorResponse(BaseModel):
    """Wire payload for ``GET /api/speaker/doctor``."""

    available_backends: list[str]
    recommended: str | None


class SpeakerSplitResponse(BaseModel):
    """Wire payload for ``POST /api/speaker/split``."""

    job: JobSnapshot


class SpeakerLaneMuteRegionResponse(BaseModel):
    """Mute region created or updated by a speaker-split lane move."""

    start_s: float
    end_s: float
    fade_out_ms: int
    fade_in_ms: int


class SpeakerMoveLaneSpanResponse(BaseModel):
    """Wire payload for ``POST /api/speaker/move-lane-span``."""

    from_lane: str
    to_lane: str
    source_start: float
    source_end: float
    mute_region: SpeakerLaneMuteRegionResponse
    words_moved: int
    history_head_id: str | None = None


__all__ = [
    "BoundaryAudition",
    "BoundaryContext",
    "SpeakerDoctorResponse",
    "SpeakerLaneMuteRegionResponse",
    "SpeakerMoveLaneSpanResponse",
    "SpeakerSplitResponse",
    "TunnelStatusResponse",
]
