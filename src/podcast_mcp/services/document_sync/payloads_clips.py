"""Clip fade, gain, edge trim and join document-command payloads."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, StrictInt, field_validator

from podcast_mcp.edits.clip_fades import ClipFadeBaseline
from podcast_mcp.edits.clip_gain import ClipGainBaseline
from podcast_mcp.models.timeline import (
    CLIP_GAIN_MAX_DB,
    CLIP_GAIN_MIN_DB,
    JOIN_FADE_LIMIT_MAX_MS,
    ClipJoinMode,
    FadeCurve,
)
from podcast_mcp.services.document_sync.payloads_fields import EditModeField
from podcast_mcp.services.document_sync.proposal_payloads import (
    OVERRIDE_DESCRIPTION,
    DocumentCommandEnvelope,
)

JoinInMode = Literal["fade", "crossfade", "cut"]


# Bounds the O(n) baseline comparison that runs inside the document transaction.
FADE_RECOMMENDATIONS_MAX = 10_000


class SetClipFadePayload(BaseModel):
    clip_id: str
    fade_in_ms: int
    fade_out_ms: int
    fade_in_curve: FadeCurve | None = Field(
        default=None, description="The fade-in shape. Left out keeps the clip's current curve."
    )
    fade_out_curve: FadeCurve | None = Field(
        default=None, description="The fade-out shape. Left out keeps the clip's current curve."
    )
    expected: ClipFadeBaseline = Field(
        description="Both saved fades and both curves captured when the edit began. A changed "
        "value returns clip_fade_changed without changing fades, history, or the journal. Read "
        "the clip's current {fade_in_ms, fade_out_ms, fade_in_curve, fade_out_curve} with "
        "podcast edit list-clips; a clip row without a curve is linear, and an omitted baseline "
        "curve is read as linear."
    )


class ClipFadeTarget(BaseModel):
    clip_id: str
    fade_in_ms: int
    fade_out_ms: int
    fade_in_curve: FadeCurve | None = Field(
        default=None, description="The fade-in shape. Left out keeps the clip's current curve."
    )
    fade_out_curve: FadeCurve | None = Field(
        default=None, description="The fade-out shape. Left out keeps the clip's current curve."
    )
    expected: ClipFadeBaseline = Field(
        description="Both saved fades and both curves of this clip captured when the edit "
        "began. An omitted curve is read as linear."
    )


class SetClipsFadePayload(BaseModel):
    fades: list[ClipFadeTarget] = Field(
        min_length=1,
        description="One target per clip, each clamped like SetClipFade. Any clip whose saved "
        "fades differ from its expected pair returns clip_fade_changed and nothing changes. "
        "One history entry covers every clip.",
    )

    @field_validator("fades")
    @classmethod
    def _distinct_clips(cls, fades: list[ClipFadeTarget]) -> list[ClipFadeTarget]:
        if len({f.clip_id for f in fades}) != len(fades):
            raise ValueError("fades must name each clip once")
        return fades


class SetClipGainPayload(BaseModel):
    clip_id: str
    gain_db: float = Field(ge=CLIP_GAIN_MIN_DB, le=CLIP_GAIN_MAX_DB, allow_inf_nan=False)
    expected: ClipGainBaseline = Field(
        description="The saved gain_db captured when the edit began. A changed value "
        "returns clip_gain_changed without changing gain, history, or the journal. Read the "
        "clip's current gain_db with podcast edit list-clips; a clip row without gain_db is at 0."
    )


class ClipGainTarget(BaseModel):
    clip_id: str
    gain_db: float = Field(ge=CLIP_GAIN_MIN_DB, le=CLIP_GAIN_MAX_DB, allow_inf_nan=False)
    expected: ClipGainBaseline = Field(
        description="The saved gain_db of this clip captured when the edit began."
    )


class SetClipsGainPayload(BaseModel):
    gains: list[ClipGainTarget] = Field(
        min_length=1,
        description="One absolute gain_db target per clip, each within -60 to +12 dB or refused. "
        "Any clip whose saved gain differs from its expected value returns "
        "clip_gain_changed and nothing changes. One history entry covers every clip.",
    )

    @field_validator("gains")
    @classmethod
    def _distinct_clips(cls, gains: list[ClipGainTarget]) -> list[ClipGainTarget]:
        if len({g.clip_id for g in gains}) != len(gains):
            raise ValueError("gains must name each clip once")
        return gains


class SetJoinFadeLimitPayload(BaseModel):
    ms: StrictInt | None = Field(
        ge=0,
        le=JOIN_FADE_LIMIT_MAX_MS,
        description=f"Longest automatic join fade in ms (default 40, 0 to {JOIN_FADE_LIMIT_MAX_MS}): "
        "a limit, not an applied length. ShareCut picks each join's fade (Fade joins, Smooth all "
        "joins, approve-time fades) up to this length, so joins can come out shorter. Null returns "
        "to the app default (render.join_fade_max_ms, 40). Fades you set yourself can be longer "
        "and no existing fade changes.",
    )


class TrimClipEdgePayload(BaseModel):
    clip_id: str
    edge: Literal["in", "out"]
    source_sec: float = Field(allow_inf_nan=False)
    mode: EditModeField
    expected_token: str = Field(
        min_length=1,
        description="The boundary revision token of this edge. Only trim_clip_edge_tool and "
        "podcast edit trim-clip mint it, so use one of them rather than a bare submit.",
    )
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )


class RollClipJoinPayload(BaseModel):
    left_clip_id: str
    right_clip_id: str
    delta_sec: float = Field(allow_inf_nan=False)
    expected_token: str = Field(min_length=1)


class SetJoinModePayload(BaseModel):
    clip_id: str
    join_in_mode: JoinInMode | ClipJoinMode


class SetClipJoinPayload(BaseModel):
    left_clip_id: str
    right_clip_id: str
    mode: JoinInMode | ClipJoinMode
    length_ms: int | None = Field(default=None, ge=0)


class ApplyFadeRecommendationsPayload(BaseModel):
    track_id: str | None = None


class ApplyFadeRecommendationListPayload(BaseModel):
    recommendations: list[dict[str, Any]] = Field(max_length=FADE_RECOMMENDATIONS_MAX)


class SetClipFadeCommand(DocumentCommandEnvelope):
    type: Literal["SetClipFade"] = "SetClipFade"
    payload: SetClipFadePayload


class SetClipsFadeCommand(DocumentCommandEnvelope):
    type: Literal["SetClipsFade"] = "SetClipsFade"
    payload: SetClipsFadePayload


class SetClipGainCommand(DocumentCommandEnvelope):
    type: Literal["SetClipGain"] = "SetClipGain"
    payload: SetClipGainPayload


class SetClipsGainCommand(DocumentCommandEnvelope):
    type: Literal["SetClipsGain"] = "SetClipsGain"
    payload: SetClipsGainPayload


class SetJoinFadeLimitCommand(DocumentCommandEnvelope):
    type: Literal["SetJoinFadeLimit"] = "SetJoinFadeLimit"
    payload: SetJoinFadeLimitPayload


class TrimClipEdgeCommand(DocumentCommandEnvelope):
    type: Literal["TrimClipEdge"] = "TrimClipEdge"
    payload: TrimClipEdgePayload


class RollClipJoinCommand(DocumentCommandEnvelope):
    type: Literal["RollClipJoin"] = "RollClipJoin"
    payload: RollClipJoinPayload


class SetJoinModeCommand(DocumentCommandEnvelope):
    type: Literal["SetJoinMode"] = "SetJoinMode"
    payload: SetJoinModePayload


class SetClipJoinCommand(DocumentCommandEnvelope):
    type: Literal["SetClipJoin"] = "SetClipJoin"
    payload: SetClipJoinPayload


class ApplyFadeRecommendationsCommand(DocumentCommandEnvelope):
    type: Literal["ApplyFadeRecommendations"] = "ApplyFadeRecommendations"
    payload: ApplyFadeRecommendationsPayload = Field(
        default_factory=ApplyFadeRecommendationsPayload
    )


class ApplyFadeRecommendationListCommand(DocumentCommandEnvelope):
    type: Literal["ApplyFadeRecommendationList"] = "ApplyFadeRecommendationList"
    payload: ApplyFadeRecommendationListPayload
