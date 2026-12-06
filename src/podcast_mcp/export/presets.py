"""The ordinary Studio export choices, distinct from configured format recipes."""

from contextlib import suppress
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.export.audio import (
    FLAC_LOSSLESS,
    M4A_AAC,
    MP3_BOUNCE,
    MP3_DELIVER,
    WAV_COPY,
    ExportFormatSpec,
)
from podcast_mcp.util.binaries import (
    FFmpegPair,
    FFmpegPairResolutionError,
    in_process_identity,
    resolve_ffmpeg_pair,
)
from podcast_mcp.util.fingerprint import file_stamp

PresetKey = Literal["wav", "mp3", "flac", "m4a"]


@dataclass(frozen=True)
class Preset:
    key: PresetKey
    spec: ExportFormatSpec
    encoder: str
    muxer: str
    label: str
    guidance: str


WAV = Preset(
    "wav", WAV_COPY, "pcm_s16le", "wav", "WAV", "Uncompressed audio for editing and handoff."
)
MP3 = Preset(
    "mp3",
    MP3_DELIVER,
    "libmp3lame",
    "mp3",
    "MP3 · 128 kbps",
    "Compressed audio commonly accepted by podcast hosts.",
)
MP3_RANGE = Preset(
    "mp3", MP3_BOUNCE, "libmp3lame", "mp3", "MP3 · 192 kbps", "Compressed audio for sharing."
)
FLAC = Preset(
    "flac",
    FLAC_LOSSLESS,
    "flac",
    "flac",
    "FLAC · lossless",
    "Smaller lossless file; check your destination's accepted formats.",
)
M4A = Preset(
    "m4a",
    M4A_AAC,
    "aac",
    "ipod",
    "M4A (AAC) · 128 kbps",
    "Compressed AAC in an MP4 audio container; check your podcast host's requirements.",
)

# Keep the order of the previously offered M4A and FLAC choices. Configured
# formats are displayed first and retain their exact recipes.
DELIVER_PRESETS = (M4A, FLAC, MP3, WAV)
BOUNCE_PRESETS = (WAV, MP3_RANGE, M4A)


class PresetRow(TypedDict):
    key: PresetKey
    spec: dict[str, Any]
    encoder: str
    muxer: str
    label: str
    guidance: str
    available: bool
    unavailable_reason: str | None


class ExportPresetCatalogue(TypedDict):
    deliver: list[PresetRow]
    bounce: list[PresetRow]


@lru_cache(maxsize=4)
def _engine_for(pair: FFmpegPair, identity: object) -> FFmpegEngine:
    # Identity is part of the cache key; the engine already caches encoder and
    # muxer listings. A replacement binary or linked build gets a new engine.
    return FFmpegEngine(_admitted_pair=pair)


def _current_engine() -> FFmpegEngine:
    pair = resolve_ffmpeg_pair()
    if pair.is_in_process:
        identity: object = in_process_identity()
    else:
        identity = file_stamp(Path(pair.ffmpeg))
    return _engine_for(pair, identity)


def preset_catalogue(engine: FFmpegEngine | None) -> ExportPresetCatalogue:
    supported: dict[tuple[str, str], bool | None] = {}
    cannot_read = False

    def row(preset: Preset) -> PresetRow:
        nonlocal cannot_read
        requirement = (preset.encoder, preset.muxer)
        if requirement not in supported:
            available = (
                None if engine is None or cannot_read else engine.supports_encode(*requirement)
            )
            supported[requirement] = available
            cannot_read = available is None
        available = supported[requirement]
        reason = (
            "FFmpeg is not ready."
            if engine is None
            else "Could not check FFmpeg's supported formats."
            if available is None
            else f"This FFmpeg build cannot write {preset.key.upper()}."
            if not available
            else None
        )
        return {
            "key": preset.key,
            "spec": {k: v for k, v in asdict(preset.spec).items() if v not in (None, (), "")},
            "encoder": preset.encoder,
            "muxer": preset.muxer,
            "label": preset.label,
            "guidance": preset.guidance,
            "available": available is True,
            "unavailable_reason": reason,
        }

    return {
        "deliver": [row(p) for p in DELIVER_PRESETS],
        "bounce": [row(p) for p in BOUNCE_PRESETS],
    }


def studio_export_presets(*, ffmpeg_ready: bool) -> ExportPresetCatalogue:
    engine = None
    if ffmpeg_ready:
        with suppress(FFmpegPairResolutionError, OSError):
            engine = _current_engine()
    return preset_catalogue(engine)
