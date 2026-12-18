from __future__ import annotations

import itertools
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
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


def _drop_defaults(model: BaseModel, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
    data: dict[str, Any] = handler(model)
    for name, field in type(model).model_fields.items():
        if field.is_required() or name not in data:
            continue
        if getattr(model, name) == field.get_default(call_default_factory=True):
            del data[name]
    return data


class SparseModel(BaseModel):
    _serialize_sparse = model_serializer(mode="wrap")(
        lambda self, handler: _drop_defaults(self, handler)
    )


class VideoSource(BaseModel):
    _serialize_video_source = model_serializer(mode="wrap")(
        lambda self, handler: (
            _drop_defaults(self, handler)
            if getattr(self, "video", None) is not None
            else handler(self)
        )
    )


def omit_default(value: object) -> bool:
    return value is None or value == [] or value == Program()


class FrameBox(SparseModel):
    aspect: Aspect
    cx: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    cy: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    zoom: float = Field(default=1.0, ge=1, allow_inf_nan=False)


class VideoStreamInfo(SparseModel):
    codec: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps_num: int = Field(gt=0)
    fps_den: int = Field(default=1, gt=0)
    vfr: bool = False
    rotation: Literal[0, 90, 180, 270] = 0
    duration_sec: NonNegativeSeconds
    start_pts_sec: Seconds = 0.0
    frame_count: int | None = Field(default=None, ge=0)
    pix_fmt: str | None = None
    hdr: Literal["hlg", "pq", "dv"] | None = None
    color: dict[str, str] | None = None
    timecode: str | None = None


class MediaStorage(SparseModel):
    mode: StorageMode
    quick_fp: str | None = None
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    bookmark: str | None = None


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


class CameraMedia(SparseModel):
    id: EntityId
    source_id: EntityId
    kind: MediaKind = "file"
    label: str | None = None
    sync: list[CameraSync] = Field(default_factory=list)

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
    framing_default: FrameBox | None = None
    wide: bool = False

    def unsynced_for(self, lead_source_id: str) -> bool:
        return not self.media or any(media.unsynced_for(lead_source_id) for media in self.media)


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


class Overlay(SparseModel):
    id: EntityId
    kind: OverlayKind
    start: NonNegativeSeconds
    end: NonNegativeSeconds
    ref: EntityId
    z: int = 0
    framing: dict[Aspect, FrameBox] | None = None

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


class CaptionSettings(SparseModel):
    enabled: bool = False
    style_id: str | None = None
    max_lines: int = Field(default=2, ge=1)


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
    outputs: list[ProgramOutput] = Field(default_factory=list)

    _serialize_wire = model_serializer(mode="wrap")(
        lambda self, handler: program_to_wire(_drop_defaults(self, handler))
    )

    @model_validator(mode="before")
    @classmethod
    def _read_wire(cls, data: Any) -> Any:
        return program_from_wire(data)
