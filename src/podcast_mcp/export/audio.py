from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.runtime import ENCODE_CANCELLED
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.atomic_render import render_atomic_all
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.write_failure import is_disk_full


@dataclass(frozen=True)
class ExportFormatSpec:
    ext: str
    codec: str | None = None
    format: str | None = None
    bitrate_kbps: int | None = None
    sample_rate: int | None = None
    channels: int | None = None
    extra_args: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExportFormatSpec:
        ext = str(raw.get("ext") or raw.get("extension") or "").lstrip(".").lower()
        if not ext:
            raise ValueError("export format requires 'ext' (e.g. mp3, flac, opus, m4a)")
        given = {key for key, value in raw.items() if value not in (None, "", [])}
        if given <= {"ext", "extension"} and ext in EXPORT_PRESETS:
            return EXPORT_PRESETS[ext]
        extra = raw.get("extra_args") or []
        if isinstance(extra, str):
            extra = [extra]
        return cls(
            ext=ext,
            codec=raw.get("codec"),
            format=raw.get("format"),
            bitrate_kbps=raw.get("bitrate_kbps"),
            sample_rate=raw.get("sample_rate"),
            channels=raw.get("channels"),
            extra_args=tuple(str(a) for a in extra),
        )


# Pinned to contracts/export-presets.json, the Studio dialog's M4A choice.
M4A_AAC = ExportFormatSpec(ext="m4a", codec="aac", format="ipod", bitrate_kbps=128)
WAV_COPY = ExportFormatSpec(ext="wav")
FLAC_LOSSLESS = ExportFormatSpec(ext="flac", codec="flac")
MP3_DELIVER = ExportFormatSpec(ext="mp3", codec="libmp3lame", bitrate_kbps=128)
MP3_BOUNCE = replace(MP3_DELIVER, bitrate_kbps=192)

EXPORT_PRESETS: dict[str, ExportFormatSpec] = {M4A_AAC.ext: M4A_AAC}

# The audio extensions an export or a clip may leave in the export folder, with their media types.
# Listing and serving exported files is closed to this set; compressed formats come before WAV.
AUDIO_EXPORT_MEDIA: Mapping[str, str] = MappingProxyType(
    {
        "mp3": "audio/mpeg",
        "m4a": "audio/mp4",
        "aac": "audio/aac",
        "opus": "audio/ogg",
        "ogg": "audio/ogg",
        "flac": "audio/flac",
        "wav": "audio/wav",
    }
)

GUEST_EXPORT_FORMATS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "mp3": MappingProxyType({"ext": "mp3", "codec": "libmp3lame", "bitrate_kbps": 128}),
        "flac": MappingProxyType({"ext": "flac", "codec": "flac"}),
        "m4a": MappingProxyType({"ext": "m4a"}),
    }
)


def require_preset_encoder(eng: FFmpegEngine, spec: ExportFormatSpec) -> None:
    """Refuse an export of a preset extension the FFmpeg build cannot encode, by name."""
    preset = EXPORT_PRESETS.get(spec.ext)
    if preset is None:
        return
    codec = spec.codec or preset.codec
    muxer = spec.format or preset.format
    if not (codec and muxer):
        return
    supported = eng.supports_encode(codec, muxer)
    if supported is None:
        raise ValueError(f"The {spec.ext} export could not read FFmpeg's encoder list.")
    if not supported:
        raise ValueError(
            f"The {spec.ext} export needs the {codec} encoder and {muxer} muxer, "
            "which this FFmpeg build does not have."
        )


def can_write_format(eng: FFmpegEngine, spec: ExportFormatSpec) -> bool:
    """Whether this FFmpeg build writes *spec*, tried on a moment of silence."""
    if not spec.ext.isalnum():
        return False
    with tempfile.TemporaryDirectory() as folder:
        silence = eng.silence(Path(folder) / "silence.wav", 0.1)
        try:
            render_audio_formats(eng, silence, [(spec, Path(folder) / f"tried.{spec.ext}")])
        except CalledProcessError as exc:
            if is_disk_full(exc):
                raise
            return False
    return True


def resolve_export_formats(export_cfg: dict[str, Any]) -> list[ExportFormatSpec]:
    """Return encoded deliverables from pipeline export config."""
    if "formats" in export_cfg:
        raw_list = export_cfg.get("formats") or []
        return [ExportFormatSpec.from_dict(item) for item in raw_list]
    bitrate = int(export_cfg.get("mp3_bitrate_kbps", 128))
    return [
        replace(MP3_DELIVER, bitrate_kbps=bitrate),
    ]


def export_wav_enabled(export_cfg: dict[str, Any]) -> bool:
    return bool(export_cfg.get("wav", True))


def specs_from_extensions(formats: list[str] | None) -> list[ExportFormatSpec]:
    """Map extension strings (e.g. bounce/GUI) to format specs."""
    exts = formats if formats else ["wav"]
    specs: list[ExportFormatSpec] = []
    for raw in exts:
        ext = str(raw).lstrip(".").lower()
        if not ext:
            continue
        if ext == "wav":
            specs.append(WAV_COPY)
        elif ext == "mp3":
            specs.append(MP3_BOUNCE)
        elif ext in EXPORT_PRESETS:
            specs.append(EXPORT_PRESETS[ext])
        else:
            specs.append(ExportFormatSpec.from_dict({"ext": ext}))
    if not specs:
        specs.append(WAV_COPY)
    return specs


def write_audio_formats(
    eng: FFmpegEngine,
    source_wav: Path,
    out_stem: Path,
    specs: list[ExportFormatSpec],
    *,
    metadata: dict[str, str] | None = None,
    max_workers: int | None = None,
    cancel_check: Callable[[], bool] | None = None,
    reap_partials: bool = False,
) -> list[Path]:
    """Copy/encode ``source_wav`` to ``out_stem.{ext}`` for each format spec.

    WAV with no codec is a plain file copy; all other specs are FFmpeg encodes
    (concurrent via ``run_parallel``). Shared by bounce and episode deliverables.
    Every file is written to a temp and all replace their destinations only after
    the last one is done: a cancel (``cancel_check()`` turning true also stops a running
    encode), or a failure before publication, leaves earlier files with these names untouched.
    ``reap_partials`` deletes temps a crashed earlier run left; pass it only while
    holding the lock that serializes writers of these files.
    """
    dests = [out_stem.with_name(f"{out_stem.name}.{spec.ext}") for spec in specs]

    def render(temps: list[Path]) -> None:
        render_audio_formats(
            eng,
            source_wav,
            list(zip(specs, temps, strict=True)),
            metadata=metadata,
            max_workers=max_workers,
            cancel_check=cancel_check,
        )

    return render_atomic_all(
        dests,
        render,
        before_publish=lambda: raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED),
        reap_partials=reap_partials,
    )


def render_audio_formats(
    eng: FFmpegEngine,
    source_wav: Path,
    outputs: list[tuple[ExportFormatSpec, Path]],
    *,
    metadata: dict[str, str] | None = None,
    max_workers: int | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    """Copy or encode into caller-owned paths without publishing them."""
    encodes: list[tuple[ExportFormatSpec, Path]] = []
    for spec, output in outputs:
        require_preset_encoder(eng, spec)
        if spec.ext == "wav" and spec.codec is None:
            raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
            copy_file_atomic(source_wav, output)
        else:
            encodes.append((spec, output))

    def encode_one(job: tuple[ExportFormatSpec, Path]) -> None:
        spec, output = job
        eng.export_audio(
            source_wav,
            output,
            codec=spec.codec,
            format=spec.format,
            bitrate_kbps=spec.bitrate_kbps,
            sample_rate=spec.sample_rate,
            channels=spec.channels,
            metadata=metadata or {},
            extra_args=list(spec.extra_args) or None,
            cancel_check=cancel_check,
        )

    run_parallel(encodes, encode_one, max_workers=max_workers)
