"""Typed inverse payloads for pipeline auto-edits stored in ``editorial.edit_log``."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from podcast_mcp.models.clip_timing import ClipTiming


class BalanceBasis(BaseModel):
    digest: str
    measured_lufs: float
    speech_gated: bool


class GateFillSource(StrEnum):
    """Where a track's gate fill comes from, in the order tried (never another track)."""

    ROOM_TONE_BED = "room_tone_bed"
    COMFORT_NOISE = "comfort_noise"


class GateFill(BaseModel):
    """Room tone laid under the track's source-gate holes (#1111).

    A recorder's noise gate (Zoom's per-participant tracks) leaves the track at digital
    silence between words, so it drops to dead air. ``path`` is the fill on the media's
    clock: the fill inside each hole, fading in and out within it, and digital silence
    everywhere else. Render sums it under the media, so own audio is untouched and our
    own mutes, cuts and pads silence it as they silence the media. It applies only while
    the media still has ``media_size`` and ``media_mtime_ns``.
    """

    source: GateFillSource
    path: str
    media_size: int = Field(ge=0)
    media_mtime_ns: int
    holes: int = Field(ge=0)
    filled_sec: float = Field(ge=0, allow_inf_nan=False)
    level_db: float = Field(allow_inf_nan=False)
    # The track's own noise under its speech, as measured; None for a recorded bed.
    noise_db: float | None = Field(default=None, allow_inf_nan=False)
    fade_ms: int = Field(ge=0)
    # 0 for the first audio stream of multi-stream media; None where it was not recorded.
    audio_stream: int | None = Field(default=None, ge=0)


class TrackLevelBefore(BaseModel):
    """Prior and applied ``gain_db`` and ``balance_basis`` for one track."""

    track_id: str
    prev_gain_db: float = Field(allow_inf_nan=False)
    applied_gain_db: float = Field(allow_inf_nan=False)
    prev_balance_basis: BalanceBasis | None = None
    applied_balance_basis: BalanceBasis | None = None


class RestoreTrackLevels(BaseModel):
    """Inverse of ``balance_levels``: restore prior staging gains and balance bases."""

    kind: Literal["restore_track_levels"] = "restore_track_levels"
    tracks: list[TrackLevelBefore] = Field(min_length=1)


class ExtractedBedEntry(BaseModel):
    """Identity of one track's extracted room-tone bed."""

    track_id: str
    path: str
    file_sha256: str


class ClearExtractedBed(BaseModel):
    """Inverse of ``extract_room_tone_beds``: clear the extracted bed from these tracks."""

    kind: Literal["clear_extracted_bed"] = "clear_extracted_bed"
    tracks: list[ExtractedBedEntry] = Field(min_length=1)


class GateFillBefore(BaseModel):
    """Prior and applied ``gate_fill`` for one dialogue track."""

    track_id: str
    prev_gate_fill: GateFill | None = None
    applied_gate_fill: GateFill | None = None


class RestoreGateFill(BaseModel):
    """Inverse of ``fill_gate_holes``: restore each track's prior ``gate_fill``."""

    kind: Literal["restore_gate_fill"] = "restore_gate_fill"
    tracks: list[GateFillBefore] = Field(min_length=1)


class DebleedSpan(BaseModel):
    """One source-clock span attenuated by pre-compression acoustic de-bleed (#5631)."""

    start_s: float = Field(ge=0.0, allow_inf_nan=False)
    end_s: float = Field(gt=0.0, allow_inf_nan=False)
    depth_db: float = Field(ge=0.0, allow_inf_nan=False)


class TrackDebleed(BaseModel):
    """Pre-compression acoustic de-bleed artifact metadata written by ``debleed_tracks`` (#5631)."""

    path: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    config_hash: str
    regime: str
    reduction_db: float = Field(default=0.0, allow_inf_nan=False)
    spans: list[DebleedSpan] = Field(default_factory=list)


class DebleedBefore(BaseModel):
    """Prior and applied ``debleed`` metadata for one dialogue track."""

    track_id: str
    prev_debleed: TrackDebleed | None = None
    applied_debleed: TrackDebleed | None = None


class RestoreDebleed(BaseModel):
    """Inverse of ``debleed_tracks``: restore each track's prior ``debleed`` metadata."""

    kind: Literal["restore_debleed"] = "restore_debleed"
    tracks: list[DebleedBefore] = Field(min_length=1)


class SplitClipPair(BaseModel):
    """Identity and timing snapshot for one clip split into ``left_clip_id`` and ``right_clip_id``."""

    track_id: str
    original_clip_id: str
    left_clip_id: str
    right_clip_id: str
    source_id: str | None = None
    split_source_sec: float = Field(allow_inf_nan=False)
    expected_gap_sec: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    original_timing: ClipTiming | None = None


class RejoinSplit(BaseModel):
    """Inverse of ``split_clips_at`` and ``approve_split``: rejoin each split clip pair."""

    kind: Literal["rejoin_split"] = "rejoin_split"
    pairs: list[SplitClipPair] = Field(min_length=1)
