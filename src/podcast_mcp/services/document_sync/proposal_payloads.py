"""Pending-operation payload models and shared command envelope for document sync."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from podcast_mcp.engines.ducking import (
    DEFAULT_ATTACK_SEC,
    DEFAULT_HOLD_SEC,
    DEFAULT_MIN_GAP_SEC,
    DEFAULT_MIN_SPEECH_SEC,
    DEFAULT_RELEASE_SEC,
)
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX, EnvelopePoint
from podcast_mcp.services.document_sync.commands import ClientRole
from podcast_mcp.services.document_sync.expected_file import FileStampBody
from podcast_mcp.util.coded_error import CodedValueError

OVERRIDE_DESCRIPTION = (
    "Apply even if the automatic audio-quality and cut-position checks would hold this "
    "edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that "
    "may run the command; the history entry and applied edits record who overrode and "
    "through which surface."
)


class ExpectedEnvelopePoint(EnvelopePoint):
    """A baseline point; unlike a new point, its identity is never implicit."""

    id: str = Field(min_length=1)


def check_unique_expected_ids(
    value: list[ExpectedEnvelopePoint],
) -> list[ExpectedEnvelopePoint]:
    """Ensure every expected envelope baseline point carries a unique ID."""
    ids = [point.id for point in value]
    if len(ids) != len(set(ids)):
        raise CodedValueError("expected_points IDs must be unique", code="invalid_payload")
    return value


class DocumentCommandEnvelope(BaseModel):
    """Shared wire fields for host/guest document command POST and MCP submit."""

    client_id: str
    client_seq: int | None = Field(default=None, ge=1)  # omit for a server-assigned sequence
    role: ClientRole = "viewer"
    command_id: str | None = None
    causation_id: str | None = None
    token: str | None = None
    structural_mode: str | None = None
    expected_file: FileStampBody | None = None


class DuckingConfigBase(BaseModel):
    """Shared ducking target, depth, timing, and plan-token fields."""

    model_config = ConfigDict(extra="forbid")

    track_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Tracks whose volume is ducked. Omitted, every unmuted music track (a music segment lane "
        "included) and every other track holding a library segment marked duck-under-dialogue. A dialogue track is refused.",
    )
    dialogue_track_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Dialogue tracks whose speech ducks the bed. Omitted, every unmuted dialogue "
        "track with a transcript.",
    )
    depth_db: float | None = Field(
        default=None,
        ge=-40.0,
        le=0.0,
        allow_inf_nan=False,
        description="How far the bed dips under speech, in dB below its own level. Omitted, the "
        "project's mix.music_under_vo_db (-18 dB by default). 0 removes an earlier dip.",
    )
    attack_sec: float = Field(
        default=DEFAULT_ATTACK_SEC,
        ge=0.0,
        le=10.0,
        allow_inf_nan=False,
        description="Seconds the bed takes to reach the dip, ending on the first word.",
    )
    hold_sec: float = Field(
        default=DEFAULT_HOLD_SEC,
        ge=0.0,
        le=10.0,
        allow_inf_nan=False,
        description="Seconds the dip holds after the last word of a run; shorter pauses are bridged.",
    )
    release_sec: float = Field(
        default=DEFAULT_RELEASE_SEC,
        ge=0.0,
        le=10.0,
        allow_inf_nan=False,
        description="Seconds the bed takes to come back to its level.",
    )
    min_gap_sec: float = Field(
        default=DEFAULT_MIN_GAP_SEC,
        ge=0.0,
        le=10.0,
        allow_inf_nan=False,
        description="Least time the bed must sit at its level between two dips; closer dips merge.",
    )
    min_speech_sec: float = Field(
        default=DEFAULT_MIN_SPEECH_SEC,
        ge=0.0,
        le=10.0,
        allow_inf_nan=False,
        description="Speech shorter than this (a click, a breath word) does not duck the bed.",
    )
    expected_plan_token: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="The plan_token of a dry run. If the project changed so the plan differs, "
        "the command is a conflict and writes nothing.",
    )


class ProposeChapterPayload(BaseModel):
    """Queue a reviewable chapter marker without mutating ``project.chapters``."""

    model_config = ConfigDict(extra="forbid")

    time: float = Field(ge=0.0, allow_inf_nan=False)
    title: str
    end: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    url: str | None = None
    review_required: bool = Field(
        default=True,
        description="False applies the edit now when the host lets assistants apply directly.",
    )
    reason: str = ""

    @model_validator(mode="after")
    def _end_not_before_time(self) -> ProposeChapterPayload:
        if self.end is not None and self.end < self.time:
            raise ValueError("chapter end must be >= time")
        return self


class ProposeDuckingPayload(DuckingConfigBase):
    """Queue a reviewable music-ducking plan without mutating track envelopes."""

    expected_points: list[ExpectedEnvelopePoint] | None = Field(
        default=None,
        max_length=ENVELOPE_POINTS_MAX,
        description="Optional baseline volume points as [{id, time, value}] checked against target tracks.",
    )
    review_required: bool = Field(
        default=True,
        description="False applies the edit now when the host lets assistants apply directly.",
    )
    reason: str = ""

    @field_validator("expected_points")
    @classmethod
    def _unique_expected_ids(
        cls, value: list[ExpectedEnvelopePoint] | None
    ) -> list[ExpectedEnvelopePoint] | None:
        if value is not None:
            return check_unique_expected_ids(value)
        return value


class ProposeEnvelopePayload(BaseModel):
    """Queue a reviewable volume envelope replacement without mutating track envelopes."""

    model_config = ConfigDict(extra="forbid")

    track_id: str
    points: list[EnvelopePoint] = Field(default_factory=list, max_length=ENVELOPE_POINTS_MAX)
    expected_points: list[ExpectedEnvelopePoint] | None = Field(
        default=None,
        max_length=ENVELOPE_POINTS_MAX,
        description="Optional track baseline volume points as [{id, time, value}].",
    )
    review_required: bool = Field(
        default=True,
        description="False applies the edit now when the host lets assistants apply directly.",
    )
    reason: str = ""

    @field_validator("expected_points")
    @classmethod
    def _unique_expected_ids(
        cls, value: list[ExpectedEnvelopePoint] | None
    ) -> list[ExpectedEnvelopePoint] | None:
        if value is not None:
            return check_unique_expected_ids(value)
        return value


class ProposeChapterCommand(DocumentCommandEnvelope):
    type: Literal["ProposeChapter"] = "ProposeChapter"
    payload: ProposeChapterPayload


class ProposeDuckingCommand(DocumentCommandEnvelope):
    type: Literal["ProposeDucking"] = "ProposeDucking"
    payload: ProposeDuckingPayload


class ProposeEnvelopeCommand(DocumentCommandEnvelope):
    type: Literal["ProposeEnvelope"] = "ProposeEnvelope"
    payload: ProposeEnvelopePayload
