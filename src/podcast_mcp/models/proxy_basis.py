"""Project facts a proxy manifest generation was built from."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ProxyClipBasis(BaseModel):
    track_id: str
    origin_track_id: str
    source_id: str | None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float = Field(gt=0, allow_inf_nan=False)
    timeline_start: float = Field(ge=0, allow_inf_nan=False)
    timeline_end: float = Field(gt=0, allow_inf_nan=False)


class ProxyProjectBasis(BaseModel):
    history_head_id: str = Field(min_length=1)
    render_hashes: dict[str, str]
    clips: dict[str, ProxyClipBasis]
