from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope

_Name = Annotated[str, Field(min_length=1)]


class SetProgramModePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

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


class PinShotPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cam: str = Field(min_length=1, description="The camera the pinned shot shows.")
    start: float = Field(ge=0, allow_inf_nan=False, description="Timeline second the pin starts.")
    end: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description=(
            "Timeline second the pin ends, after start. Omit it to pin to the next cut: "
            "the end of the shot under start, else the next shot's start, else the episode end."
        ),
    )
    also: list[_Name] = Field(
        default_factory=list,
        description="Cameras shown beside cam, for a split or a grid of up to 9 cameras.",
    )

    @model_validator(mode="after")
    def _ordered_and_distinct(self) -> PinShotPayload:
        if self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        if _repeats(self.cam, self.also):
            raise ValueError("also must name each other camera once and not cam")
        return self


class UnpinShotsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_ids: list[_Name] | None = Field(
        default=None, min_length=1, description="The shots to unpin. Give this or start and end."
    )
    start: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, description="Start of a range of pins to unpin."
    )
    end: float | None = Field(
        default=None, gt=0, allow_inf_nan=False, description="End of a range of pins to unpin."
    )

    @model_validator(mode="after")
    def _ids_xor_range(self) -> UnpinShotsPayload:
        ranged = self.start is not None or self.end is not None
        if (self.shot_ids is not None) == ranged:
            raise ValueError("give shot_ids or a start and end range, not both or neither")
        if ranged and (self.start is None or self.end is None or self.end <= self.start):
            raise ValueError("a range needs start and end, with end after start")
        return self


class SetShotAnglePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str = Field(min_length=1, description="The shot to re-angle. It becomes pinned.")
    cam: str = Field(min_length=1, description="The camera the shot shows.")
    also: list[_Name] = Field(
        default_factory=list,
        description="Cameras shown beside cam, for a split or a grid of up to 9 cameras.",
    )

    @model_validator(mode="after")
    def _distinct_cameras(self) -> SetShotAnglePayload:
        if _repeats(self.cam, self.also):
            raise ValueError("also must name each other camera once and not cam")
        return self


class MarkShotsReviewedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_ids: list[_Name] | None = Field(
        default=None,
        min_length=1,
        description="The shots a person watched. Omit it for every unreviewed director shot.",
    )


def _repeats(cam: str, also: list[str]) -> bool:
    return cam in also or len(set(also)) != len(also)


class SetProgramModeCommand(DocumentCommandEnvelope):
    type: Literal["SetProgramMode"] = "SetProgramMode"
    payload: SetProgramModePayload


class SetDirectorParamsCommand(DocumentCommandEnvelope):
    type: Literal["SetDirectorParams"] = "SetDirectorParams"
    payload: SetDirectorParamsPayload


class PinShotCommand(DocumentCommandEnvelope):
    type: Literal["PinShot"] = "PinShot"
    payload: PinShotPayload


class UnpinShotsCommand(DocumentCommandEnvelope):
    type: Literal["UnpinShots"] = "UnpinShots"
    payload: UnpinShotsPayload


class SetShotAngleCommand(DocumentCommandEnvelope):
    type: Literal["SetShotAngle"] = "SetShotAngle"
    payload: SetShotAnglePayload


class MarkShotsReviewedCommand(DocumentCommandEnvelope):
    type: Literal["MarkShotsReviewed"] = "MarkShotsReviewed"
    payload: MarkShotsReviewedPayload


VideoCommand = (
    SetProgramModeCommand
    | SetDirectorParamsCommand
    | PinShotCommand
    | UnpinShotsCommand
    | SetShotAngleCommand
    | MarkShotsReviewedCommand
)
