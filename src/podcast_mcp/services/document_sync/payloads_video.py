from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from podcast_mcp.models.video import (
    MAX_FPS,
    MAX_FPS_DEN,
    MAX_FPS_NUM,
    Aspect,
    CaptionLook,
    FrameBoxChange,
    HexColor,
    LowerThirdAlign,
    OverlayKind,
    VideoFont,
)
from podcast_mcp.services.document_sync.payloads_times import TimesHead
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope

_Name = Annotated[str, Field(min_length=1)]


class SetProgramModePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "manual"] = Field(
        description="auto: the director cuts the whole show now and re-cuts the window around "
        "each later edit. manual: shots stay as they are and edits only move them."
    )


class SetCameraWidePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: str = Field(min_length=1, description="The camera.")
    wide: bool = Field(
        description="Whether it shows everyone. The director uses such a camera to cover cuts and "
        "to break up long shots, and as a person's angle only when they have no other."
    )


class SetCameraFollowsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: str = Field(min_length=1, description="The camera.")
    track_id: str = Field(
        min_length=1,
        description="The dialogue track of the person it films. The director shows the camera when "
        "they talk, and its picture is lined up with that track's recording.",
    )


class SetCameraLabelPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: str = Field(min_length=1, description="The camera.")
    label: str = Field(
        description="Its new name, up to 100 characters. Buttons, shots and messages use it, and "
        "add the camera's number where cameras share a name. Hand-off files have the name alone."
    )
    instead_of: str | None = Field(
        default=None,
        description="What the camera was called when this name was picked. Where it has another "
        "name by now, that one stays: camera_name_changed.",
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


class WatchedStretch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: float = Field(ge=0, allow_inf_nan=False, description="Timeline second it starts.")
    end: float = Field(gt=0, allow_inf_nan=False, description="Timeline second it ends.")
    times_head_id: _Name = Field(description="The history head its times were read from.")

    @model_validator(mode="after")
    def _ordered(self) -> WatchedStretch:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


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
    times_head_id: TimesHead = None
    watched: list[WatchedStretch] = Field(
        default_factory=list,
        max_length=1000,
        description="For a live switch during which the show was edited: what was watched before "
        "each edit, oldest first. start and end are the stretch since the last one.",
    )

    @model_validator(mode="after")
    def _ordered_and_distinct(self) -> PinShotPayload:
        if self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        if _repeats(self.cam, self.also):
            raise ValueError("also must name each other camera once and not cam")
        if self.watched and (self.end is None or self.times_head_id is None):
            raise ValueError("watched goes with end and times_head_id")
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


class FramingBox(FrameBoxChange):
    model_config = ConfigDict(extra="forbid")


_BOX = "A crop, or with whole all of the picture, black beside it."


_Framing = dict[Aspect, FramingBox]
_OverlayId = Annotated[str, Field(min_length=1, description="The overlay to change.")]
_Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=60, pattern=r"^[^\x00-\x1f\x7f-\x9f]*$"),
]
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
    framing: _Framing | None = Field(default=None, description=f"For each output aspect. {_BOX}")
    whole: bool | None = Field(
        default=None,
        description="Not for a lower third. true shows all of the picture in every aspect, with "
        "black beside it; false fills the frame and crops what is over. Without this and framing "
        "a still shows whole and b-roll fills the frame.",
    )
    media_path: _Name | None = Field(
        default=None,
        description="A media file inside the project folder. The same step adds it as source ref.",
    )
    source_start: _Sec | None = Field(
        default=None, description="B-roll only: the second of its clip it starts at."
    )
    sound: bool | None = Field(
        default=None,
        description="B-roll only: true plays its file's own sound too, on a track of its own that "
        "follows the b-roll. It is silent without this.",
    )
    name: _Line | None = Field(
        default=None, description="Lower third only: the name to show for the speaker's own."
    )
    subtitle: _Line | None = Field(
        default=None, description="Lower third only: a smaller line under the name."
    )
    align: LowerThirdAlign | None = Field(
        default=None, description="Lower third only: the side it stands on. Left if omitted."
    )
    times_head_id: TimesHead = None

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
    times_head_id: TimesHead = None


class TrimOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId
    start: _Sec | None = Field(default=None, description="New start. Omit it to keep the start.")
    end: _Sec | None = Field(default=None, description="New end. Omit it to keep the end.")
    times_head_id: TimesHead = None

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
        default=None, description=f"Replaces every crop. An empty object clears them. {_BOX}"
    )
    whole: bool | None = Field(
        default=None, description="As in AddOverlay. The crops stay for when it is false again."
    )
    start: _Sec | None = None
    end: _Sec | None = None
    z: _Row | None = None
    source_start: _Sec | None = Field(
        default=None,
        description="The second of its clip b-roll starts at. Without it, a new start time that "
        "changes the length moves this along, and another ref starts at 0.",
    )
    sound: bool | None = Field(
        default=None,
        description="As in AddOverlay. false takes the sound off its track again. true also lines up a "
        "sound that was moved by hand with the b-roll again. Without it, the sound of another file "
        "plays where the old one was moved by hand.",
    )
    name: _Line | None = Field(default=None, description='"" shows the speaker\'s own name again.')
    subtitle: _Line | None = Field(default=None, description='"" takes the line away.')
    align: LowerThirdAlign | None = None
    times_head_id: TimesHead = None

    @model_validator(mode="after")
    def _names_a_change(self) -> UpdateOverlayPayload:
        if not self.model_dump(exclude={"overlay_id", "times_head_id"}, exclude_none=True):
            raise ValueError("name at least one change")
        if _backwards(self.start, self.end):
            raise ValueError("end must be after start")
        if _misfiled(self.framing):
            raise ValueError("each framing box must sit under its own aspect")
        return self


class RemoveOverlayPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overlay_id: _OverlayId


_InsteadOf = Annotated[
    FramingBox | None,
    Field(
        description="The crop that showed when this one was worked out, as by an auto-frame. "
        "Where another one shows by now, that one is newer and stays: crop_changed."
    ),
]


def _framing_problem(
    framing: FramingBox | None, clear: object, instead_of: FramingBox | None
) -> str | None:
    if (framing is None) != bool(clear):
        return "give framing or clear, not both or neither"
    if instead_of is not None and (framing is None or framing.aspect != instead_of.aspect):
        return "instead_of goes with a framing of the same aspect"
    return None


class SetShotFramingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str = Field(min_length=1, description="The shot to frame.")
    camera_id: _Name | None = Field(
        default=None,
        description="The camera the crop is for. Once the shot shows another one, the crop is "
        "refused (shot_not_found). Without it the crop goes to the camera the shot shows.",
    )
    framing: FramingBox | None = Field(
        default=None,
        description="The crop for its aspect; the shot's other aspects keep theirs. "
        "With whole true it shows all of the picture instead, black beside it, and with whole "
        "false it fills the frame again. What such a box leaves out of the crop stays. "
        "The shot becomes pinned.",
    )
    clear: Aspect | None = Field(
        default=None, description="Instead of framing: the aspect whose crop to remove."
    )
    instead_of: _InsteadOf = None

    @model_validator(mode="after")
    def _one_change(self) -> SetShotFramingPayload:
        if problem := _framing_problem(self.framing, self.clear, self.instead_of):
            raise ValueError(problem)
        return self


class SetCameraFramingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: str = Field(min_length=1, description="The camera to frame.")
    framing: FramingBox | None = Field(
        default=None,
        description="The crop, for its aspect, of this camera's shots that have none of their own. "
        "The camera's other aspects keep theirs. With whole true they show all of the picture "
        "instead, black beside it, and with whole false they fill the frame again. What such a box "
        "leaves out of the crop stays.",
    )
    clear: Aspect | None = Field(
        default=None, description="Instead of framing: the aspect whose crop to remove."
    )
    instead_of: _InsteadOf = None

    @model_validator(mode="after")
    def _one_change(self) -> SetCameraFramingPayload:
        if problem := _framing_problem(self.framing, self.clear, self.instead_of):
            raise ValueError(problem)
        return self


class FoundShotCrop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: _Name
    camera_id: _Name = Field(description="The camera the crop is for.")
    framing: FramingBox | None = Field(
        default=None, description="Its crop. Without one the shot uses its camera's."
    )
    instead_of: FramingBox = Field(description="The crop that showed when this one was found.")


class FoundCameraCrop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: _Name
    framing: FramingBox = Field(description="For the shots without a crop of their own.")


class AutoFrameShotsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aspect: Aspect = Field(description="The shape that all of the crops are for.")
    shots: list[FoundShotCrop] = Field(
        default_factory=list,
        description="The shots to change. None is pinned by it. One that is gone, or shows another "
        "camera or crop by now, is newer and stays as it is (newer_shot_ids).",
    )
    cameras: list[FoundCameraCrop] = Field(
        default_factory=list,
        description="Cameras without a crop for the shape. One that has one by now keeps it.",
    )

    @model_validator(mode="after")
    def _crops_of_one_shape(self) -> AutoFrameShotsPayload:
        if not self.shots and not self.cameras:
            raise ValueError("give shots, cameras or both")
        boxes = [row.framing for row in self.cameras]
        boxes += [box for row in self.shots for box in (row.framing, row.instead_of) if box]
        if any(box.aspect != self.aspect for box in boxes):
            raise ValueError("every crop must be for the aspect")
        return self


class SetCaptionsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = Field(default=None, description="Burn captions into the picture.")
    style_id: CaptionLook | None = Field(
        default=None,
        description="default is bold white with an outline, bold is larger and in capitals, "
        "clean is smaller on a dark box.",
    )
    max_lines: Annotated[int, Field(ge=1, strict=True)] | None = Field(
        default=None, description="Most lines on screen at once."
    )

    @model_validator(mode="after")
    def _names_a_change(self) -> SetCaptionsPayload:
        if not self.model_dump(exclude_none=True):
            raise ValueError("name at least one change")
        return self


class OutputRate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aspect: Aspect
    fps_num: int = Field(ge=1, le=MAX_FPS_NUM, strict=True)
    fps_den: int = Field(default=1, ge=1, le=MAX_FPS_DEN, strict=True)

    @model_validator(mode="after")
    def _within_cap(self) -> OutputRate:
        if self.fps_num > MAX_FPS * self.fps_den:
            raise ValueError(f"the frame rate must not exceed {MAX_FPS}")
        return self


class SetOutputsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outputs: list[OutputRate] = Field(
        default_factory=list,
        description="The frame rate to export an aspect at, as fps_num over fps_den. "
        "The aspects left out keep theirs, and 4:5 uses the rate of 9:16.",
    )
    clear: bool = Field(
        default=False,
        description="Instead of outputs: every aspect exports at its preset's own rate again.",
    )

    @model_validator(mode="after")
    def _distinct_aspects(self) -> SetOutputsPayload:
        if self.clear == bool(self.outputs):
            raise ValueError("give outputs or clear, not both or neither")
        if len({o.aspect for o in self.outputs}) != len(self.outputs):
            raise ValueError("name each aspect once")
        return self


class SetVideoColorsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: HexColor | None = Field(
        default=None, description="Name titles and captions, as #RRGGBB. The rest keep theirs."
    )
    box: HexColor | None = Field(
        default=None, description="The box behind name titles and Clean captions."
    )
    highlight: HexColor | None = Field(
        default=None, description="The word being said, in captions that mark it."
    )
    clear: bool = Field(default=False, description="Instead of colors: the usual ones again.")

    @model_validator(mode="after")
    def _one_change(self) -> SetVideoColorsPayload:
        if self.clear == any((self.text, self.box, self.highlight)):
            raise ValueError("give a color or clear, not both or neither")
        return self


class SetVideoFontPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    font: VideoFont = Field(
        description="The font of name titles and captions. inter is the usual one, nunito is "
        "round, source_serif has serifs, and bebas_neue is tall and only has capitals."
    )


class SetProgramModeCommand(DocumentCommandEnvelope):
    type: Literal["SetProgramMode"] = "SetProgramMode"
    payload: SetProgramModePayload


class SetCameraWideCommand(DocumentCommandEnvelope):
    type: Literal["SetCameraWide"] = "SetCameraWide"
    payload: SetCameraWidePayload


class SetCameraFollowsCommand(DocumentCommandEnvelope):
    type: Literal["SetCameraFollows"] = "SetCameraFollows"
    payload: SetCameraFollowsPayload


class SetCameraLabelCommand(DocumentCommandEnvelope):
    type: Literal["SetCameraLabel"] = "SetCameraLabel"
    payload: SetCameraLabelPayload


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


class SetShotFramingCommand(DocumentCommandEnvelope):
    type: Literal["SetShotFraming"] = "SetShotFraming"
    payload: SetShotFramingPayload


class SetCameraFramingCommand(DocumentCommandEnvelope):
    type: Literal["SetCameraFraming"] = "SetCameraFraming"
    payload: SetCameraFramingPayload


class AutoFrameShotsCommand(DocumentCommandEnvelope):
    type: Literal["AutoFrameShots"] = "AutoFrameShots"
    payload: AutoFrameShotsPayload


class SetCaptionsCommand(DocumentCommandEnvelope):
    type: Literal["SetCaptions"] = "SetCaptions"
    payload: SetCaptionsPayload


class SetVideoColorsCommand(DocumentCommandEnvelope):
    type: Literal["SetVideoColors"] = "SetVideoColors"
    payload: SetVideoColorsPayload


class SetVideoFontCommand(DocumentCommandEnvelope):
    type: Literal["SetVideoFont"] = "SetVideoFont"
    payload: SetVideoFontPayload


class SetOutputsCommand(DocumentCommandEnvelope):
    type: Literal["SetOutputs"] = "SetOutputs"
    payload: SetOutputsPayload


VideoCommand = (
    SetProgramModeCommand
    | SetDirectorParamsCommand
    | SetCameraWideCommand
    | SetCameraFollowsCommand
    | SetCameraLabelCommand
    | PinShotCommand
    | UnpinShotsCommand
    | SetShotAngleCommand
    | MarkShotsReviewedCommand
    | AddOverlayCommand
    | MoveOverlayCommand
    | TrimOverlayCommand
    | UpdateOverlayCommand
    | RemoveOverlayCommand
    | SetShotFramingCommand
    | SetCameraFramingCommand
    | AutoFrameShotsCommand
    | SetCaptionsCommand
    | SetVideoColorsCommand
    | SetVideoFontCommand
    | SetOutputsCommand
)
