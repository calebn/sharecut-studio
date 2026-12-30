from __future__ import annotations

import copy
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_serializer, model_validator

from podcast_mcp.models import clip_timing
from podcast_mcp.models.clip_presence import serialize_clip_presence
from podcast_mcp.models.clip_timing import ClipTiming, VirtualPiece
from podcast_mcp.models.edit_inverses import BalanceBasis, GateFill, TrackDebleed
from podcast_mcp.models.project_format import serialize_timeline_join_fade, serialize_track_intent
from podcast_mcp.models.proxy_basis import ProxyProjectBasis
from podcast_mcp.models.source_clipping import SourceClippingRegion
from podcast_mcp.models.video import (
    Camera,
    MediaStorage,
    Program,
    VideoSource,
    VideoStreamInfo,
    omit_default,
)
from podcast_mcp.util.contracts import contract_constant
from podcast_mcp.util.intervals import merge_intervals

# Track volume fader range (dB), on top of the pipeline's staging gain_db.
FADER_MIN_DB = float(contract_constant("audio-limits.json", "fader_min_db"))


FADER_MAX_DB = float(contract_constant("audio-limits.json", "fader_max_db"))


CLIP_GAIN_MIN_DB = FADER_MIN_DB


CLIP_GAIN_MAX_DB = FADER_MAX_DB


JOIN_FADE_LIMIT_MAX_MS = int(contract_constant("join-length-limits.json", "join_fade_limit_max_ms"))


class TrackRole(StrEnum):
    DIALOGUE = "dialogue"
    MUSIC = "music"
    SFX = "sfx"
    INTRO = "intro"
    OUTRO = "outro"


class ClipJoinMode(StrEnum):
    """How an incoming clip meets the previous clip at render time."""

    FADE = "fade"
    CROSSFADE = "crossfade"
    CUT = "cut"


class FadeCurve(StrEnum):
    """The shape of a clip edge's fade. Linear is the default and is left out of the file."""

    LINEAR = "linear"
    EQUAL_POWER = "equal_power"
    S = "s"


class SourceSpan(BaseModel):
    """``[start_s, end_s)`` in source-media seconds."""

    start_s: float = Field(allow_inf_nan=False)
    end_s: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> SourceSpan:
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        return self


class RoomToneFill(SourceSpan):
    """Room tone tiled under a muted span: this stretch of ``source_id``'s audio.

    ``source_id`` names a ``sources[]`` entry (a recorded room-tone bed); ``None`` is
    air sampled from the track's own media.
    """

    start_s: float = Field(ge=0, allow_inf_nan=False)
    source_id: str | None = None


MUTE_FADE_MS = 5


class ClipMuteRegion(SourceSpan):
    """Source-media span muted inside a clip (mute-in-place).

    Render fades the clip out over the span's first ``fade_out_ms`` and back in over
    its last ``fade_in_ms`` (an approved tighten mute widens the span by the padded
    cut's fades, so the cut itself is silent). ``fill`` is the room tone laid under it
    (``tighten.filler_pad_mode: room_tone``), digital silence when None. A clip cut
    through the region keeps it whole, so the span may run past the clip's source
    edges and the clip stays silent up to its cut edge.
    """

    fill: RoomToneFill | None = None
    fade_out_ms: int = Field(default=MUTE_FADE_MS, ge=0)
    fade_in_ms: int = Field(default=MUTE_FADE_MS, ge=0)
    # None: fully muted. A negative value turns the span down by that many dB instead
    # (Lower, #1434); a lowered span takes no ``fill``.
    gain_db: float | None = Field(default=None, lt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _lowered_span_takes_no_fill(self) -> ClipMuteRegion:
        if self.gain_db is not None and self.fill is not None:
            raise ValueError("a lowered mute region (gain_db) takes no room-tone fill")
        return self


class MediaAsset(BaseModel):
    path: str
    duration_sec: float | None = None
    sample_rate: int | None = None
    channels: int | None = None


class TrackProxy(BaseModel):
    """Segmented FX source-clock guest proxy under artifacts/proxy/{id}/{hash}/."""

    hash: str
    chunk_sec: float = 60.0
    overlap_ms: int = 200
    chunk_count: int
    duration_sec: float
    codec: str = "mp3"
    bitrate_kbps: int = 64
    object_store_prefix: str | None = None
    object_store_uploaded_at: str | None = None


class ProxyOccurrenceBinding(BaseModel):
    artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_track_id: str
    bakes_mutes: bool


class ProxyPublishedArtifact(TrackProxy):
    hash: str = Field(pattern=r"^(?:[0-9a-f]{16}|[0-9a-f]{64})$")
    context_track_id: str
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_sha256: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(min_length=1)

    @model_validator(mode="after")
    def _complete_chunks(self) -> ProxyPublishedArtifact:
        if len(self.chunk_sha256) != self.chunk_count:
            raise ValueError("Proxy chunk digests must match the declared chunk count")
        return self


class ProxyManifestGeneration(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    project_basis: ProxyProjectBasis
    tracks: dict[str, ProxyPublishedArtifact]
    artifacts: dict[str, ProxyPublishedArtifact]
    occurrences: dict[str, ProxyOccurrenceBinding]


class RoomToneOrigin(BaseModel):
    """Where a track's room-tone bed was cut from, when the pipeline extracted it.

    Only an extracted bed carries this; a recorded or assigned bed has none. ``source_id``
    is the source recording the excerpt came from (None for the track's primary media) and
    ``source_start``/``source_end`` are seconds in it. ``source_path`` and ``media_sha256``
    identify the source independently of its size and modification time.
    ``file_sha256`` names the written bed. The level, speech and check fields record validation.
    """

    kind: Literal["extracted"] = "extracted"
    source_id: str | None = None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float = Field(gt=0, allow_inf_nan=False)
    source_path: str
    media_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    media_size: int = Field(ge=0)
    media_mtime_ns: int
    extractor_rev: int = Field(ge=1)
    file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    floor_db: float = Field(allow_inf_nan=False)
    bed_rms_db: float = Field(allow_inf_nan=False)
    speech_prob: float | None = Field(default=None, allow_inf_nan=False)
    checks: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ordered(self) -> RoomToneOrigin:
        if self.source_end <= self.source_start:
            raise ValueError("room-tone origin needs source_end after source_start")
        return self


class Track(BaseModel):
    id: str
    label: str
    role: TrackRole = TrackRole.DIALOGUE
    speaker: str | None = None
    media: MediaAsset | None = None
    # Optional recorded quiet bed (raw/room-tone/{session}/{participant}.wav;
    # the older raw/room-tone/{participant}.wav path still works for existing
    # projects). Filler pads prefer this over room tone sampled from the track
    # (engines/room_tone.py) when filler_pad_mode is room_tone.
    room_tone: MediaAsset | None = None
    # Set only when the pipeline extracted that bed from the track's own audio
    # (engines/room_tone_extract.py); a recorded or assigned bed leaves it None.
    room_tone_origin: RoomToneOrigin | None = None
    room_tone_auto_extract_disabled: bool = False
    # Written by the pipeline's fill_gate_holes step (engines/gate_fill.py).
    gate_fill: GateFill | None = None
    # Staging gain the pipeline's balance step writes (dialogue toward target LUFS).
    gain_db: float = 0.0
    balance_basis: BalanceBasis | None = None
    # The user's saved volume on top of the staging gain; balance never touches it.
    fader_db: float = Field(default=0.0, ge=FADER_MIN_DB, le=FADER_MAX_DB)
    # Saved mix mute: the mix, play and bounce leave the track out. Edits,
    # stems and analysis still cover it, so it stays in sync for an unmute.
    muted: bool = False
    # Written by the pipeline's pre-compression debleed_tracks step (#5631).
    debleed: TrackDebleed | None = None
    debleed_disabled: bool = False
    proxy: TrackProxy | None = None
    timeline_empty: bool = False

    _serialize_intent = model_serializer(mode="wrap")(
        lambda self, handler: serialize_track_intent(self, handler)
    )

    @model_validator(mode="after")
    def _origin_needs_bed(self) -> Track:
        if self.room_tone_origin is not None and self.room_tone is None:
            raise ValueError("a room-tone origin needs the room-tone bed it describes")
        if self.room_tone_origin is not None and self.room_tone_auto_extract_disabled:
            raise ValueError(
                "an extracted room-tone bed cannot be disabled for automatic extraction"
            )
        return self

    @property
    def output_gain_db(self) -> float:
        """Gain the mix applies to this track: staging gain plus the fader."""
        return self.gain_db + self.fader_db


class ClipBleedRestore(BaseModel):
    """Occurrence-owned automatic attenuation choices bound to exact recording bytes."""

    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    regions: list[SourceSpan]

    @model_validator(mode="after")
    def _canonical_regions(self) -> ClipBleedRestore:
        if any(region.start_s < 0 for region in self.regions):
            raise ValueError("bleed Restore regions require nonnegative source bounds")
        self.regions = [
            SourceSpan(start_s=start, end_s=end)
            for start, end in merge_intervals((r.start_s, r.end_s) for r in self.regions)
        ]
        return self


class SegmentRef(BaseModel):
    """Where a clip came from in the segment library, kept so a later slice can see drift.

    ``content_sha256`` is the stored version's ``SegmentFile.content_sha256`` at insert time.
    """

    model_config = {"extra": "forbid", "frozen": True}

    segment_id: str
    version: int = Field(ge=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


_FADE_CURVE_LINEAR = FadeCurve.LINEAR
_OBJECT_NEW = object.__new__
_OBJECT_SETATTR = object.__setattr__
_CLIP_NESTED_FIELDS = ("bleed_restore", "timing", "segment_ref")
_CLIP_COPY_FIELDS = frozenset(
    {
        "id",
        "track_id",
        "source_start",
        "source_end",
        "timeline_start",
        "source_id",
        "fade_in_ms",
        "fade_out_ms",
        "fade_in_curve",
        "fade_out_curve",
        "gain_db",
        "join_in_mode",
        "mute_regions",
        "auto_reduction",
        *_CLIP_NESTED_FIELDS,
    }
)


class Clip(BaseModel):
    id: str
    track_id: str
    source_start: float
    source_end: float
    timeline_start: float
    source_id: str | None = None
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    fade_in_curve: FadeCurve = FadeCurve.LINEAR
    fade_out_curve: FadeCurve = FadeCurve.LINEAR
    gain_db: float = Field(
        default=0.0, ge=CLIP_GAIN_MIN_DB, le=CLIP_GAIN_MAX_DB, allow_inf_nan=False
    )
    join_in_mode: ClipJoinMode = ClipJoinMode.FADE
    # Source-media mute holes honoured at render (tighten.edit_mode=mute).
    mute_regions: list[ClipMuteRegion] = Field(default_factory=list)
    # Whether automatic track-level bleed reduction applies to this clip (#5910).
    auto_reduction: bool = True
    bleed_restore: ClipBleedRestore | None = None
    # Steps and clock drift over source time; None = one constant shift (the default).
    # Validated against source_start/source_end when the Clip is built only: code that assigns
    # those fields afterwards must re-run timing.validate_within(source_start, source_end).
    timing: ClipTiming | None = None
    # Set on clips an Insert made from a saved segment; None for every other clip.
    segment_ref: SegmentRef | None = None

    # Keep the serializer callable free of a return annotation so Pydantic preserves Clip's schema.
    _serialize_automatic_presence = model_serializer(mode="wrap")(
        lambda self, handler: serialize_clip_presence(self, handler, _FADE_CURVE_LINEAR)
    )

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Clip:
        if (
            type(self) is Clip
            and self.__pydantic_extra__ is None
            and self.__pydantic_private__ is None
            and self.__dict__.keys() <= _CLIP_COPY_FIELDS
        ):
            copied = _OBJECT_NEW(Clip)
            if memo is None:
                memo = {}
            memo[id(self)] = copied
            d = self.__dict__.copy()
            mr = d.get("mute_regions")
            if mr is not None:
                hit = memo.get(id(mr))
                if hit is not None:
                    d["mute_regions"] = hit
                elif mr:
                    d["mute_regions"] = copy.deepcopy(mr, memo)
                else:
                    fresh_mr: list[ClipMuteRegion] = []
                    memo[id(mr)] = fresh_mr
                    d["mute_regions"] = fresh_mr
            for field_name in _CLIP_NESTED_FIELDS:
                val = d.get(field_name)
                if val is not None:
                    d[field_name] = copy.deepcopy(val, memo)
            _OBJECT_SETATTR(copied, "__dict__", d)
            _OBJECT_SETATTR(copied, "__pydantic_fields_set__", set(self.__pydantic_fields_set__))
            _OBJECT_SETATTR(copied, "__pydantic_extra__", None)
            _OBJECT_SETATTR(copied, "__pydantic_private__", None)
            return copied
        return super().__deepcopy__(memo)

    @model_validator(mode="after")
    def _timing_within_source(self) -> Clip:
        if self.timing is not None:
            self.timing.validate_within(self.source_start, self.source_end)
        return self

    @property
    def timeline_end(self) -> float:
        tl, a, b = self.timeline_start, self.source_start, self.source_end
        return tl + (b - a) if self.timing is None else self.timing.timeline_end(tl, a, b)

    @property
    def time_scale(self) -> float:  # timeline seconds per source second (1 without drift)
        return 1.0 if self.timing is None else self.timing.scale

    def virtual_pieces(self) -> list[VirtualPiece]:
        """``[(src_a, src_b, tl_a)]``: the step-free pieces this clip plays as."""
        if self.timing is None:
            return [(self.source_start, self.source_end, self.timeline_start)]
        return self.timing.pieces(self.source_start, self.source_end, self.timeline_start)

    def source_to_timeline(self, source_s: float) -> float | None:
        """Timeline second of a source second; None inside a skipped span or outside the clip.

        A step exactly at ``source_s`` belongs to the later piece; ``source_end`` maps to the end.
        """
        found = clip_timing.source_in_pieces(self.virtual_pieces(), self.time_scale, source_s)
        return self.timeline_end if found is None and source_s == self.source_end else found

    def timeline_to_source(self, timeline_s: float) -> float | None:
        """Source second at a timeline second; None inside an inserted hole or outside the clip."""
        return clip_timing.timeline_in_pieces(self.virtual_pieces(), self.time_scale, timeline_s)


class ChapterMarker(BaseModel):
    time: float
    title: str
    image_url: str | None = None


class AutomationPoint(BaseModel):
    id: str = Field(min_length=1, frozen=True)
    time: float = Field(ge=0, allow_inf_nan=False)
    value: float = Field(allow_inf_nan=False)


class AutomationEnvelope(BaseModel):
    track_id: str
    parameter: str = "volume"
    points: list[AutomationPoint] = Field(default_factory=list)

    @property
    def is_volume(self) -> bool:
        """True for the gain envelope that ``SetEnvelope`` and the renderer own."""
        return self.parameter == "volume"

    @model_validator(mode="after")
    def _unique_point_ids(self) -> AutomationEnvelope:
        ids = [point.id for point in self.points]
        if len(ids) != len(set(ids)):
            raise ValueError("automation envelope point IDs must be unique")
        return self


class ProcessingEffect(BaseModel):
    effect: str
    params: dict[str, Any] = Field(default_factory=dict)
    bypass: bool = False


class ProcessingChain(BaseModel):
    track_id: str
    effects: list[ProcessingEffect] = Field(default_factory=list)


class SourceRecording(VideoSource):
    id: str
    path: str
    speaker: str | None = None
    label: str | None = None
    offset_sec: float = 0.0
    duration_sec: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    clipping_regions: list[SourceClippingRegion] = Field(default_factory=list)
    # The encoder hit its region cap; clipping after the last region went unrecorded.
    clipping_truncated: bool = False
    video: VideoStreamInfo | None = Field(default=None, exclude_if=omit_default)
    storage: MediaStorage | None = Field(default=None, exclude_if=omit_default)


class TimelineSection(BaseModel):
    duration_sec: float | None = None
    tracks: list[Track] = Field(default_factory=list)
    clips: list[Clip] = Field(default_factory=list)
    join_fade_max_ms: int | None = Field(default=None, ge=0, le=JOIN_FADE_LIMIT_MAX_MS)
    cameras: list[Camera] = Field(default_factory=list, exclude_if=omit_default)
    program: Program = Field(default_factory=Program, exclude_if=omit_default)

    # Omit return annotation so Pydantic keeps TimelineSection's schema.
    _serialize_join_fade_limit = model_serializer(mode="wrap")(
        lambda self, handler: serialize_timeline_join_fade(self, handler)
    )
