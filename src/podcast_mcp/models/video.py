from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from fractions import Fraction
from functools import cache
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from podcast_mcp.models.clip_timing import MAX_DRIFT_PPM
from podcast_mcp.models.video_wire import program_from_wire, program_to_wire

MIN_SYNC_CONFIDENCE = 3.0
MAX_SYNC_STEPS = 200
MAX_FPS_NUM = 240000
MAX_FPS_DEN = 1001
MAX_FPS = 240

Seconds = Annotated[float, Field(allow_inf_nan=False)]
NonNegativeSeconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]
EntityId = Annotated[str, Field(min_length=1)]
Aspect = Literal["16:9", "9:16", "1:1"]
SyncMethod = Literal["ledger", "audio", "clap", "timecode", "manual"]
MediaKind = Literal["file", "chapter", "segment"]
StorageMode = Literal["clone", "reference", "copy"]
ShotSource = Literal["auto", "pinned"]
OverlayKind = Literal["broll", "still", "lower_third"]
LowerThirdAlign = Literal["left", "center", "right"]


@cache
def _defaults(model: type[BaseModel]) -> tuple[tuple[str, Any], ...]:
    """Kept per class: asking pydantic again for each of a long show's shots slows every edit."""
    return tuple(
        (name, field.get_default(call_default_factory=True))
        for name, field in model.model_fields.items()
        if not field.is_required()
    )


#: The context of a dump in which empty lists and parts are written out, and shots with their ends.
#: A merge needs them: an empty list that is left out can't be told from one that isn't there.
WHOLE = {"whole": True}


def _drop_defaults(
    model: BaseModel, handler: SerializerFunctionWrapHandler, info: SerializationInfo
) -> dict[str, Any]:
    data: dict[str, Any] = handler(model)
    for name, default in _defaults(type(model)):
        if info.context == WHOLE and isinstance(default, list | BaseModel):
            continue
        if name in data and getattr(model, name) == default:
            del data[name]
    return data


class SparseModel(BaseModel):
    _serialize_sparse = model_serializer(mode="wrap")(
        lambda self, handler, info: _drop_defaults(self, handler, info)
    )


class VideoSource(BaseModel):
    _serialize_video_source = model_serializer(mode="wrap")(
        lambda self, handler, info: (
            _drop_defaults(self, handler, info)
            if getattr(self, "video", None) is not None
            else handler(self)
        )
    )


def omit_default(value: object) -> bool:
    return value is None or value == [] or value == Program()


class FrameBox(SparseModel):
    """How a picture fills a frame of *aspect*: a crop, or all of it with black beside it."""

    aspect: Aspect
    cx: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    cy: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    zoom: float = Field(default=1.0, ge=1, allow_inf_nan=False)
    #: Shows all of the picture. The crop stays beside it, for when it is to fill the frame again.
    whole: bool = False

    def over(self, shown: FrameBox | None) -> FrameBox:
        """This box as a change of the one that is *shown*.

        One that says whether all of the picture shows is about that, so what it leaves out of
        the crop stays as it was. Any other is a crop of its own.
        """
        given = self.model_fields_set
        if shown is None or "whole" not in given:
            return self
        kept = {k: getattr(shown, k) for k in ("cx", "cy", "zoom") if k not in given}
        return self.model_copy(update=kept)


class FrameBoxChange(FrameBox):
    """A box that somebody sent. It is written with all they gave, also where that is the default,
    since ``over`` keeps what was left out."""

    @model_serializer(mode="wrap")
    def _keep_what_was_given(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {key: value for key, value in data.items() if key in self.model_fields_set}


_CENTER_FROM: dict[str, tuple[Aspect, ...]] = {
    "16:9": ("1:1", "9:16"),
    "9:16": ("1:1", "16:9"),
    "1:1": ("9:16", "16:9"),
    "4:5": ("16:9",),
}


def crop_for(framing: Mapping[Aspect, FrameBox] | None, aspect: str) -> FrameBox | None:
    """The framing made for *aspect*. A 4:5 picture borrows the one of 9:16, then of 1:1."""
    held = {str(name): box for name, box in (framing or {}).items()}
    wanted = ("9:16", "1:1") if aspect == "4:5" else (aspect,)
    return next((held[name] for name in wanted if name in held), None)


def shown_dimensions(
    width: int, height: int, rotation: int, pixel_shape: Fraction
) -> tuple[int, int]:
    """The size of a stored picture once its pixels are square and it is turned upright."""
    if pixel_shape != 1:
        width = max(2, 2 * round(width * pixel_shape / 2))
    return (height, width) if rotation in (90, 270) else (width, height)


class VideoStreamInfo(SparseModel):
    codec: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps_num: int = Field(gt=0)
    fps_den: int = Field(default=1, gt=0)
    vfr: bool = False
    rotation: Literal[0, 90, 180, 270] = 0
    #: How wide a pixel is for its height, before the rotation. HDV and AVCHD have 4:3 ones.
    sar_num: int = Field(default=1, gt=0)
    sar_den: int = Field(default=1, gt=0)
    duration_sec: NonNegativeSeconds
    #: The time on the clock inside the file at which the file starts, not its first picture.
    start_pts_sec: Seconds = 0.0
    frame_count: int | None = Field(default=None, ge=0)
    pix_fmt: str | None = None
    hdr: Literal["hlg", "pq", "dv"] | None = None
    color: dict[str, str] | None = None
    timecode: str | None = None

    @property
    def shown_size(self) -> tuple[int, int]:
        """The size of the picture as people see it, which every crop and layout counts in."""
        shape = Fraction(self.sar_num, self.sar_den)
        return shown_dimensions(self.width, self.height, self.rotation, shape)

    @property
    def square_pixel_size(self) -> tuple[int, int] | None:
        """What to scale a picture with oblong pixels to before a crop, else ``None``."""
        size = self.shown_size
        stored = shown_dimensions(self.width, self.height, self.rotation, Fraction(1))
        return None if size == stored else size


SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class RemoteCopy(SparseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: str = Field(min_length=1)
    key: str = Field(min_length=1)
    sha256: str
    size_bytes: int = Field(ge=0)
    verified_at: str
    released: bool = False

    @field_validator("sha256")
    @classmethod
    def _sha256_is_lowercase_hex(cls, value: str) -> str:
        if not SHA256_HEX.fullmatch(value):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return value

    @field_validator("verified_at")
    @classmethod
    def _verified_at_is_iso(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value


class MediaStorage(SparseModel):
    mode: StorageMode
    quick_fp: str | None = None
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    bookmark: str | None = None
    remote: RemoteCopy | None = Field(default=None, exclude_if=omit_default)

    @model_validator(mode="after")
    def _remote_copy_is_consistent(self) -> MediaStorage:
        remote = self.remote
        if remote is None:
            return self
        if self.sha256 is not None and self.sha256 != remote.sha256:
            raise ValueError("a remote copy must match the stored sha256")
        if self.size_bytes is not None and self.size_bytes != remote.size_bytes:
            raise ValueError("a remote copy must match the stored size")
        if remote.released:
            if self.mode == "reference":
                raise ValueError("a file kept in place is never released")
            if self.sha256 is None or self.size_bytes is None:
                raise ValueError("a released file needs its sha256 and size recorded")
        return self


class SyncStep(BaseModel):
    at_sec: NonNegativeSeconds
    delta_sec: Seconds


class CameraSync(SparseModel):
    id: EntityId
    lead_source_id: EntityId
    offset_sec: Seconds
    drift_ppm: float = Field(default=0.0, ge=-MAX_DRIFT_PPM, le=MAX_DRIFT_PPM, allow_inf_nan=False)
    steps: list[SyncStep] = Field(default_factory=list, max_length=MAX_SYNC_STEPS)
    lip_offset_ms: Seconds = 0.0
    method: SyncMethod
    confidence: NonNegativeSeconds
    confirmed: bool = False

    @model_validator(mode="after")
    def _steps_sorted_and_unique(self) -> CameraSync:
        times = [step.at_sec for step in self.steps]
        if any(later <= earlier for earlier, later in itertools.pairwise(times)):
            raise ValueError("sync steps must have strictly increasing at_sec")
        return self

    @property
    def usable(self) -> bool:
        return self.confidence >= MIN_SYNC_CONFIDENCE or self.confirmed or self.method == "manual"

    @property
    def unsynced(self) -> bool:
        return not self.usable

    @property
    def found(self) -> bool:
        """Whether the sound or a person gave this place, which the room's clock can't."""
        return self.usable and self.method != "ledger"


#: What the id of a row that was made from another one ends in.
_MADE_FROM = re.compile(r"\+\d+$")


class CameraMedia(SparseModel):
    id: EntityId
    source_id: EntityId
    kind: MediaKind = "file"
    label: str | None = None
    sync: list[CameraSync] = Field(default_factory=list)
    #: Rows for recordings that are not in the project now. Each counts again once its own is back.
    left_sync: list[CameraSync] = Field(default_factory=list)

    @property
    def landed_row_id(self) -> str:
        """The row that landing measured. Those it made from that one add a number."""
        return f"sync_{self.id}"

    @property
    def landed_sync(self) -> list[CameraSync]:
        """The rows that landing made. They put the file at one place, by several recordings."""
        return [row for row in self.sync if row.id.startswith(self.landed_row_id)]

    def same_place(self, one: CameraSync, other: CameraSync) -> bool:
        """Whether two rows say the same by two recordings: one was made from the other."""
        return self.measured_as(one) == self.measured_as(other)

    def measured_as(self, row: CameraSync) -> str:
        """The id that all rows made from one measurement go back to."""
        landed = self.landed_row_id
        return landed if row.id.startswith(landed) else _MADE_FROM.sub("", row.id)

    def id_beside(self, row: CameraSync, taken: Collection[str]) -> str:
        """An id for a row made from *row*, or that takes its place."""
        first = self.measured_as(row)
        mark = "_" if first == self.landed_row_id else "+"
        ids = itertools.chain([first], (f"{first}{mark}{n}" for n in itertools.count(1)))
        return next(row_id for row_id in ids if row_id not in taken)

    def new_row_id(self, wanted: str, other: Collection[str] = ()) -> str:
        """*wanted*, or that with a number: an id for a row that was measured by itself, that is
        none of *other*.

        With the id of another row, also a held one, the two would move together."""
        taken = {*other, *(self.measured_as(row) for row in (*self.sync, *self.left_sync))}
        ids = itertools.chain([wanted], (f"{wanted}_{n}" for n in itertools.count(1)))
        return next(row_id for row_id in ids if row_id not in taken)

    def sync_for(self, lead_source_id: str) -> CameraSync | None:
        return next((row for row in self.sync if row.lead_source_id == lead_source_id), None)

    def unsynced_for(self, lead_source_id: str) -> bool:
        row = self.sync_for(lead_source_id)
        return row is None or row.unsynced


class Camera(SparseModel):
    id: EntityId
    label: str
    follows_track_id: EntityId
    media: list[CameraMedia] = Field(default_factory=list)
    #: The crops its shots use when they have none of their own, by the aspect each is for.
    framing: dict[Aspect, FrameBox] | None = None
    wide: bool = False

    def crop_for(self, aspect: str) -> FrameBox | None:
        """Its crop for *aspect*, or the center of another one without its zoom.

        So a zoom made for upright clips leaves the wide show alone, and a square clip still
        looks at the face the upright crop was put on. One that is shown whole for another
        aspect fills this one.
        """
        own = crop_for(self.framing, aspect)
        if own is not None or not self.framing:
            return own
        near = next(self.framing[name] for name in _CENTER_FROM[aspect] if name in self.framing)
        return near.model_copy(update={"zoom": 1.0, "whole": False})

    def unsynced_for(self, lead_source_id: str) -> bool:
        return not self.media or any(media.unsynced_for(lead_source_id) for media in self.media)


def camera_name(camera: Camera, cameras: Sequence[Camera]) -> str:
    """The camera's label, with its number in the show where it has none or shares it.

    ``cameraName`` in the web app follows the same rule, so a message names the camera as its
    buttons do.
    """
    number = next(n for n, other in enumerate(cameras, 1) if other.id == camera.id)
    label = camera.label.strip()
    if not label:
        return f"Camera {number}"
    shared = any(other.id != camera.id and other.label.strip() == label for other in cameras)
    return f"{label} (camera {number})" if shared else label


class Shot(SparseModel):
    id: EntityId
    start: NonNegativeSeconds
    end: NonNegativeSeconds
    cam: EntityId
    also: list[str] = Field(default_factory=list)
    source: ShotSource = "auto"
    reviewed: bool = False
    reason: str | None = None
    framing: dict[Aspect, FrameBox] | None = None

    @model_validator(mode="after")
    def _end_after_start(self) -> Shot:
        if self.end <= self.start:
            raise ValueError("shot end must be greater than start")
        return self


class OverlaySound(SparseModel):
    """The sound of b-roll's own file, which plays on a track and follows the b-roll."""

    #: The source with the sound: its second *t* is second *t* of the b-roll's file.
    ref: EntityId
    #: Its volume: what brings it to the level of the talk, or with *volume_set* what someone chose.
    gain_db: float = Field(default=0.0, allow_inf_nan=False)
    volume_set: bool = False
    #: Its fades. Without any the sound clicks where it is cut out of a longer one.
    fade_in_ms: NonNegativeInt = 10
    fade_out_ms: NonNegativeInt = 10
    #: The clips that someone moved by hand, so they don't follow until that is wanted again.
    moved_clips: tuple[EntityId, ...] = ()

    @property
    def moved(self) -> bool:
        return bool(self.moved_clips)


class Overlay(SparseModel):
    id: EntityId
    kind: OverlayKind
    start: NonNegativeSeconds
    end: NonNegativeSeconds
    ref: EntityId
    z: int = 0
    framing: dict[Aspect, FrameBox] | None = None
    #: For b-roll: the second of its clip it starts at.
    source_start: NonNegativeSeconds = 0.0
    #: For b-roll that plays its own sound too (``edits/overlay_sound.py``).
    sound: OverlaySound | None = None
    #: For a lower third: the name to show for *ref*'s own, the line under it, and its side.
    name: str | None = None
    subtitle: str | None = None
    align: LowerThirdAlign = "left"

    @model_validator(mode="after")
    def _end_after_start(self) -> Overlay:
        if self.end <= self.start:
            raise ValueError("overlay end must be greater than start")
        return self


class Director(SparseModel):
    enabled: bool = False
    ruleset: str = "v1"
    min_shot_sec: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    max_shot_sec: float = Field(default=12.0, gt=0, allow_inf_nan=False)
    interjection_sec: float = Field(default=0.8, ge=0, allow_inf_nan=False)
    lead_in_sec: float = Field(default=0.12, ge=0, allow_inf_nan=False)
    recut_window_sec: float = Field(default=12.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _min_not_above_max(self) -> Director:
        if self.min_shot_sec > self.max_shot_sec:
            raise ValueError("min_shot_sec must not exceed max_shot_sec")
        return self


#: The caption looks someone can choose.
CaptionLook = Literal["default", "bold", "clean"]


class CaptionSettings(SparseModel):
    enabled: bool = False
    #: A `CaptionLook`. Older projects can hold any other name, which looks like "default".
    style_id: str | None = None
    max_lines: int = Field(default=2, ge=1)


HexColor = Annotated[str, StringConstraints(to_upper=True, pattern=r"^#[0-9A-Fa-f]{6}$")]


class VideoColors(SparseModel):
    """The show's own colors for name titles and captions."""

    text: HexColor = "#FFFFFF"
    #: Behind name titles and Clean captions.
    box: HexColor = "#0F172A"
    #: The word being said, in captions that mark it.
    highlight: HexColor = "#FFD400"


#: The font of name titles and captions, one of those that come with ShareCut.
VideoFont = Literal["inter", "nunito", "source_serif", "bebas_neue"]


class ProgramOutput(SparseModel):
    id: EntityId
    aspect: Aspect
    preset: str | None = None
    framing_default: FrameBox | None = None
    social_candidate_id: str | None = None
    fps_num: int = Field(default=30, ge=1, le=MAX_FPS_NUM)
    fps_den: int = Field(default=1, ge=1, le=MAX_FPS_DEN)

    @model_validator(mode="after")
    def _fps_within_cap(self) -> ProgramOutput:
        if self.fps_num > MAX_FPS * self.fps_den:
            raise ValueError("fps_num over fps_den must not exceed 240")
        return self


class Program(SparseModel):
    director: Director = Field(default_factory=Director)
    shots: list[Shot] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)
    captions: CaptionSettings = Field(default_factory=CaptionSettings)
    colors: VideoColors = Field(default_factory=VideoColors)
    font: VideoFont = "inter"
    outputs: list[ProgramOutput] = Field(default_factory=list)

    _serialize_wire = model_serializer(mode="wrap")(
        lambda self, handler, info: (
            _drop_defaults(self, handler, info)
            if info.context == WHOLE
            else program_to_wire(_drop_defaults(self, handler, info))
        )
    )

    @model_validator(mode="before")
    @classmethod
    def _read_wire(cls, data: Any) -> Any:
        return program_from_wire(data)
