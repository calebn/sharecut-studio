from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.export.audio import (
    AUDIO_EXPORT_MEDIA,
    EXPORT_PRESETS,
    ExportFormatSpec,
    export_wav_enabled,
    resolve_export_formats,
)

from .export_variant_types import (
    _EXT,
    _FORMAT_FIELDS,
    _MP3_CHANNEL_COUNTS,
    _MP3_SAMPLE_RATES,
    TARGET_INTEGRATED_LUFS,
    ExportTarget,
    _format_record,
    _VariantValidationError,
)


def master_target_for(choice: ExportTarget, defaults: EffectiveConfig) -> MasterTarget:
    """Resolve the target integrated LUFS, true peak, and LRA for an export target."""
    configured = MasterTarget.from_defaults(defaults)
    return MasterTarget(TARGET_INTEGRATED_LUFS[choice], configured.true_peak_db, configured.lra)


def _positive_integer(raw: Any, field: str, low: int, high: int) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or not low <= raw <= high:
        raise _VariantValidationError(f"variant {field} must be an integer from {low} to {high}")
    return raw


def _parse_variant_format(raw: Mapping[str, Any]) -> ExportFormatSpec:
    if set(raw) - _FORMAT_FIELDS:
        raise _VariantValidationError("variant format contains unsupported fields")
    ext = raw.get("ext", raw.get("extension"))
    if not isinstance(ext, str) or not _EXT.fullmatch(ext.lower().lstrip(".")):
        raise _VariantValidationError("Choose a supported audio format with a safe extension")
    ext = ext.lower().lstrip(".")
    if "ext" in raw and "extension" in raw and raw["ext"] != raw["extension"]:
        raise _VariantValidationError("variant format has conflicting extensions")
    extra = raw.get("extra_args")
    if extra not in (None, [], (), ""):
        raise _VariantValidationError("variant exports do not accept extra FFmpeg arguments")
    codec, muxer = raw.get("codec"), raw.get("format")
    bitrate = _positive_integer(raw.get("bitrate_kbps"), "bitrate_kbps", 8, 512)
    sample_rate = _positive_integer(raw.get("sample_rate"), "sample_rate", 8000, 192000)
    channels = _positive_integer(raw.get("channels"), "channels", 1, 8)
    if ext == "wav":
        if any(value is not None for value in (codec, muxer, bitrate, sample_rate, channels)):
            raise _VariantValidationError(
                "variant WAV is a plain copy and does not accept encoder options"
            )
        return ExportFormatSpec(ext="wav")
    if ext == "mp3":
        if codec not in (None, "libmp3lame") or muxer not in (None, "mp3"):
            raise _VariantValidationError(
                "MP3 variants require the libmp3lame encoder and mp3 muxer"
            )
        if (sample_rate is not None and sample_rate not in _MP3_SAMPLE_RATES) or (
            channels is not None and channels not in _MP3_CHANNEL_COUNTS
        ):
            raise _VariantValidationError(
                "MP3 variants require a libmp3lame-supported sample rate and channel count"
            )
        return ExportFormatSpec(
            ext="mp3",
            codec="libmp3lame",
            format="mp3",
            bitrate_kbps=bitrate or 128,
            sample_rate=sample_rate,
            channels=channels,
        )
    if ext == "flac":
        if codec not in (None, "flac") or muxer not in (None, "flac") or bitrate is not None:
            raise _VariantValidationError("FLAC variants require the flac encoder and muxer")
        return ExportFormatSpec(
            ext="flac", codec="flac", format="flac", sample_rate=sample_rate, channels=channels
        )
    if ext == "m4a":
        preset = EXPORT_PRESETS["m4a"]
        if any(value is not None for value in (sample_rate, channels)):
            raise _VariantValidationError("M4A variants use the tested AAC delivery settings")
        if codec not in (None, preset.codec) or muxer not in (None, preset.format):
            raise _VariantValidationError("M4A variants require the AAC encoder and ipod muxer")
        if bitrate not in (None, preset.bitrate_kbps):
            raise _VariantValidationError("M4A variants use the tested AAC bitrate")
        return preset
    if ext not in AUDIO_EXPORT_MEDIA:
        raise _VariantValidationError("variant format is not a supported audio extension")
    raise _VariantValidationError(f"{ext} is not an enabled variant format")


def _resolve_formats(
    defaults: EffectiveConfig, formats: list[dict[str, Any]] | None
) -> tuple[ExportFormatSpec, ...]:
    export_cfg = dict(defaults.get("export") or {})
    if formats is not None:
        export_cfg["formats"] = formats
    if "formats" in export_cfg:
        raw_formats = [] if export_cfg["formats"] is None else export_cfg["formats"]
        if not isinstance(raw_formats, list) or any(
            not isinstance(item, Mapping) for item in raw_formats
        ):
            raise _VariantValidationError("variant formats must be a list of records")
        explicit_specs = [_parse_variant_format(item) for item in raw_formats]
    else:
        explicit_specs = [
            _parse_variant_format(_format_record(item))
            for item in resolve_export_formats(export_cfg)
        ]
    extensions = [spec.ext for spec in explicit_specs]
    if len(extensions) != len(set(extensions)):
        raise _VariantValidationError("variant formats must select unique audio extensions")
    specs = list(explicit_specs)
    if export_wav_enabled(export_cfg) and "wav" not in extensions:
        specs.insert(0, ExportFormatSpec(ext="wav"))
    if not specs:
        raise _VariantValidationError("variant formats must select at least one audio extension")
    return tuple(specs)
