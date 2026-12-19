"""Program director document command payloads: the director's mode and its settings."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class SetProgramModePayload(BaseModel):
    mode: Literal["auto", "manual"] = Field(
        description="auto: the director cuts the whole show now and re-cuts the window around "
        "each later edit. manual: shots stay as they are and edits only move them."
    )


class SetDirectorParamsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_shot_sec: float | None = Field(
        default=None, description="Shortest shot.", gt=0, allow_inf_nan=False
    )
    max_shot_sec: float | None = Field(
        default=None,
        description="Longest shot, at least twice min_shot_sec.",
        gt=0,
        allow_inf_nan=False,
    )
    interjection_sec: float | None = Field(
        default=None,
        description="Speech shorter than this does not switch the angle.",
        ge=0,
        allow_inf_nan=False,
    )
    lead_in_sec: float | None = Field(
        default=None,
        description="How far ahead of a speaker's first word the cut lands.",
        ge=0,
        allow_inf_nan=False,
    )
    recut_window_sec: float | None = Field(
        default=None,
        description="How far either side of an edit the director re-cuts.",
        gt=0,
        allow_inf_nan=False,
    )


class SetProgramModeCommand(DocumentCommandEnvelope):
    type: Literal["SetProgramMode"] = "SetProgramMode"
    payload: SetProgramModePayload


class SetDirectorParamsCommand(DocumentCommandEnvelope):
    type: Literal["SetDirectorParams"] = "SetDirectorParams"
    payload: SetDirectorParamsPayload


VideoCommand = SetProgramModeCommand | SetDirectorParamsCommand
