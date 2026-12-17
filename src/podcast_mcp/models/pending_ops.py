"""Typed proposal payloads for reviewable pending chapter, ducking, and envelope ops."""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Bounds O(n) baseline comparisons and stored proposal envelopes.
ENVELOPE_POINTS_MAX = 10_000


class EditTimebase(StrEnum):
    """Clock used by an ``EditDecision``'s ``start`` / ``end`` fields."""

    SOURCE = "source"
    TIMELINE = "timeline"


class EnvelopePoint(BaseModel):
    """One volume automation keyframe in timeline seconds and linear gain."""

    id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    time: float = Field(ge=0, allow_inf_nan=False)
    value: float = Field(allow_inf_nan=False)


class ChapterProposal(BaseModel):
    """Pending proposal to add a timeline chapter marker."""

    model_config = ConfigDict(extra="forbid")

    time: float = Field(ge=0.0, allow_inf_nan=False)
    title: str
    end: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    url: str | None = None

    @field_validator("title")
    @classmethod
    def _non_empty_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("chapter title must be non-empty")
        return stripped

    @model_validator(mode="after")
    def _end_not_before_time(self) -> ChapterProposal:
        if self.end is not None and self.end < self.time:
            raise ValueError("chapter end must be >= time")
        return self


class DuckingProposal(BaseModel):
    """Pending proposal to duck music/segment tracks under dialogue speech."""

    model_config = ConfigDict(extra="forbid")

    track_ids: list[str] | None = Field(default=None, min_length=1, max_length=64)
    dialogue_track_ids: list[str] | None = Field(default=None, min_length=1, max_length=64)
    depth_db: float | None = Field(default=None, ge=-40.0, le=0.0, allow_inf_nan=False)
    attack_sec: float = Field(default=0.25, ge=0.0, le=10.0, allow_inf_nan=False)
    hold_sec: float = Field(default=0.35, ge=0.0, le=10.0, allow_inf_nan=False)
    release_sec: float = Field(default=0.8, ge=0.0, le=10.0, allow_inf_nan=False)
    min_gap_sec: float = Field(default=0.80, ge=0.0, le=10.0, allow_inf_nan=False)
    min_speech_sec: float = Field(default=0.12, ge=0.0, le=10.0, allow_inf_nan=False)
    expected_plan_token: str | None = Field(default=None, min_length=1, max_length=128)
    expected_points: list[EnvelopePoint] | None = Field(
        default=None, max_length=ENVELOPE_POINTS_MAX
    )
    target_track_ids: list[str] = Field(default_factory=list)
    resolved_depth_db: float | None = Field(default=None, ge=-40.0, le=0.0, allow_inf_nan=False)
    region_count: int | None = Field(default=None, ge=0)
    point_count: int | None = Field(default=None, ge=0)
    plan_token: str | None = Field(default=None, min_length=1, max_length=128)


def _check_unique_point_ids(points: list[EnvelopePoint], field_name: str) -> list[EnvelopePoint]:
    ids = [point.id for point in points]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{field_name} IDs must be unique")
    return points


class EnvelopeProposal(BaseModel):
    """Pending proposal to replace a track's volume automation envelope."""

    model_config = ConfigDict(extra="forbid")

    track_id: str = Field(min_length=1)
    points: list[EnvelopePoint] = Field(default_factory=list, max_length=ENVELOPE_POINTS_MAX)
    expected_points: list[EnvelopePoint] | None = Field(
        default=None, max_length=ENVELOPE_POINTS_MAX
    )
    point_count: int | None = Field(default=None, ge=0)

    @field_validator("track_id")
    @classmethod
    def _non_empty_track_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("track_id must be non-empty")
        return stripped

    @field_validator("points")
    @classmethod
    def _unique_point_ids(cls, value: list[EnvelopePoint]) -> list[EnvelopePoint]:
        return _check_unique_point_ids(value, "points")

    @field_validator("expected_points")
    @classmethod
    def _unique_expected_ids(cls, value: list[EnvelopePoint] | None) -> list[EnvelopePoint] | None:
        if value is not None:
            _check_unique_point_ids(value, "expected_points")
        return value


class CommandProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    command_type: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    proposed_command_id: str = Field(min_length=1)
    base_head_id: str = Field(min_length=1)
    summary: str
    overrides_audio_checks: bool = False


def command_proposal_matches_type(decision: Any) -> Any:
    if (decision.type == "command") != (decision.command_proposal is not None):
        raise ValueError("command_proposal is set if and only if type is command")
    return decision
