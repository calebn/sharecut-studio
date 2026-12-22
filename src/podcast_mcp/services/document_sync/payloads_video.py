from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from podcast_mcp.models.video import Aspect, FrameBox, OverlayKind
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


class OverlayFrameBox(FrameBox):
    model_config = ConfigDict(extra="forbid")


_Framing = dict[Aspect, OverlayFrameBox]
_OverlayId = Annotated[str, Field(min_length=1, description="The overlay to change.")]
_Row = Annotated[int, Field(ge=0, strict=True)]
_Sec = Annotated[float, Field(ge=0, allow_inf_nan=False)]


def _misfiled(framing: _Framing | None) -> bool:
    return any(box.aspect != aspect for aspect, box in (framing or {}).items())


def _backwards(start: float | None, end: float | None) -> bool:
    return start is not None and end is not None and end <= start


class AddOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: OverlayKind = Field(
        description="broll plays a video clip, still shows an image, lower_third names a speaker."
    )
    ref: str = Field(
        min_length=1,
        description="The media source id for broll and still, the speaker or track id for "
        "lower_third.",
    )
    start: _Sec = Field(description="Timeline second the overlay starts.")
    end: _Sec = Field(description="Timeline second the overlay ends, after start.")
    z: _Row = Field(
        default=0, description="Row. A higher row shows on top; one row holds one at a time."
    )
    framing: _Framing | None = Field(default=None, description="A crop for each output aspect.")
    media_path: _Name | None = Field(
        default=None,
        description="A media file inside the project folder. The same step adds it as source ref.",
    )

    @model_validator(mode="after")
    def _ordered(self) -> AddOverlayPayload:
        if _backwards(self.start, self.end):
            raise ValueError("end must be after start")
        if _misfiled(self.framing):
            raise ValueError("each framing box must sit under its own aspect")
        return self


class MoveOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId
    start: _Sec = Field(description="Timeline second it starts now. It keeps its length.")
    z: _Row | None = Field(default=None, description="The row to move it to.")


class TrimOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId
    start: _Sec | None = Field(default=None, description="New start. Omit it to keep the start.")
    end: _Sec | None = Field(default=None, description="New end. Omit it to keep the end.")

    @model_validator(mode="after")
    def _names_an_edge(self) -> TrimOverlayPayload:
        if self.start is None and self.end is None:
            raise ValueError("give start, end or both")
        if _backwards(self.start, self.end):
            raise ValueError("end must be after start")
        return self


class UpdateOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId
    ref: _Name | None = Field(default=None, description="Another media source, speaker or track.")
    media_path: _Name | None = Field(
        default=None, description="As in AddOverlay, for a ref the project does not have yet."
    )
    framing: _Framing | None = Field(
        default=None, description="Replaces every crop. An empty object clears them."
    )
    start: _Sec | None = None
    end: _Sec | None = None
    z: _Row | None = None

    @model_validator(mode="after")
    def _names_a_change(self) -> UpdateOverlayPayload:
        if not self.model_dump(exclude={"overlay_id"}, exclude_none=True):
            raise ValueError("name at least one change")
        if _backwards(self.start, self.end):
            raise ValueError("end must be after start")
        if _misfiled(self.framing):
            raise ValueError("each framing box must sit under its own aspect")
        return self


class RemoveOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId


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


class AddOverlayCommand(DocumentCommandEnvelope):
    type: Literal["AddOverlay"] = "AddOverlay"
    payload: AddOverlayPayload


class MoveOverlayCommand(DocumentCommandEnvelope):
    type: Literal["MoveOverlay"] = "MoveOverlay"
    payload: MoveOverlayPayload


class TrimOverlayCommand(DocumentCommandEnvelope):
    type: Literal["TrimOverlay"] = "TrimOverlay"
    payload: TrimOverlayPayload


class UpdateOverlayCommand(DocumentCommandEnvelope):
    type: Literal["UpdateOverlay"] = "UpdateOverlay"
    payload: UpdateOverlayPayload


class RemoveOverlayCommand(DocumentCommandEnvelope):
    type: Literal["RemoveOverlay"] = "RemoveOverlay"
    payload: RemoveOverlayPayload


VideoCommand = (
    SetProgramModeCommand
    | SetDirectorParamsCommand
    | PinShotCommand
    | UnpinShotsCommand
    | SetShotAngleCommand
    | MarkShotsReviewedCommand
    | AddOverlayCommand
    | MoveOverlayCommand
    | TrimOverlayCommand
    | UpdateOverlayCommand
    | RemoveOverlayCommand
)
