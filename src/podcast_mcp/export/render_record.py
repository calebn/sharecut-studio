"""The export render record: which edit head and input digests the canonical audio was rendered from."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import mastered_path, read_mastered_hash
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import (
    IN_PROCESS_LABEL,
    IN_PROCESS_SOURCE,
    FFmpegPairResolutionError,
    in_process_identity,
    resolve_ffmpeg_pair,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.process import IN_PROCESS_FFMPEG

RECORD_NAME = "export_render.json"
RECORD_VERSION = 1
EXPORT_AUDIO_REUSE_REV = 1


def export_render_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / RECORD_NAME


def file_stamps(paths: Iterable[Path]) -> dict[str, list[int]]:
    """The ``[size, mtime_ns]`` stamp of each of *paths*, by file name."""
    return {path.name: list(file_stamp(path).content) for path in paths}


def valid_stamps(files: object) -> bool:
    """Whether *files* maps names to ``[size, mtime_ns]`` integer pairs."""
    return isinstance(files, dict) and all(
        isinstance(stamp, list)
        and len(stamp) == 2
        and all(isinstance(part, int) and not isinstance(part, bool) for part in stamp)
        for stamp in files.values()
    )


def _valid_audio_inputs(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(name, str) and isinstance(digest, str) and bool(digest)
        for name, digest in value.items()
    )


def _valid_audio_ctimes(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(name, str) and isinstance(ctime, int) and not isinstance(ctime, bool)
        for name, ctime in value.items()
    )


def _in_process_build_tag() -> str:
    version, build_id = in_process_identity()
    return f"in_process:{'.'.join(map(str, version))}:{build_id}"


def _ffmpeg_build_tag(eng: FFmpegEngine) -> str | None:
    getter = getattr(eng, "ffmpeg_build_tag", None)
    if callable(getter):
        tag = getter()
        if isinstance(tag, str) and tag.strip():
            return tag
    if not isinstance(eng, FFmpegEngine):
        return None
    ffmpeg = getattr(eng, "ffmpeg", None)
    source = getattr(eng, "source", None)
    if not isinstance(ffmpeg, str) or not isinstance(source, str):
        return None
    if source == IN_PROCESS_SOURCE or ffmpeg in (IN_PROCESS_FFMPEG, IN_PROCESS_LABEL):
        return _in_process_build_tag()
    ffprobe_raw = getattr(eng, "ffprobe", None)
    ffprobe = ffprobe_raw if isinstance(ffprobe_raw, str) else None
    try:
        pair = resolve_ffmpeg_pair(ffmpeg, ffprobe)
        if pair.is_in_process:
            return _in_process_build_tag()
        stamp = file_stamp(Path(pair.ffmpeg))
    except (FFmpegPairResolutionError, OSError):
        return None
    ver = ".".join(map(str, pair.version))
    return f"{pair.source}:{ver}:{stamp.size}:{stamp.mtime_ns}:{stamp.ctime_ns}"


def audio_export_input_digest(
    project: EpisodeProject,
    eng: FFmpegEngine,
    source_wav: Path,
    spec: ExportFormatSpec,
    *,
    metadata: Mapping[str, str],
) -> str | None:
    """SHA-256 hex digest of every input that determines an exported audio file's bytes, or None."""
    try:
        resolved_source = source_wav.resolve(strict=True)
        source_stamp = file_stamp(resolved_source)
    except OSError:
        return None
    mastered_hash: str | None = None
    try:
        if resolved_source == mastered_path(project).resolve():
            mastered_hash = read_mastered_hash(project)
    except OSError:
        pass
    is_plain_wav = spec.ext == "wav" and spec.codec is None
    ffmpeg_build: str | None = None
    if not is_plain_wav:
        ffmpeg_build = _ffmpeg_build_tag(eng)
        if ffmpeg_build is None:
            return None
    payload = {
        "rev": EXPORT_AUDIO_REUSE_REV,
        "source_path": str(resolved_source),
        "source_stamp": list(source_stamp),
        "mastered_hash": mastered_hash,
        "spec": {
            "ext": spec.ext,
            "codec": spec.codec,
            "format": spec.format,
            "bitrate_kbps": spec.bitrate_kbps,
            "sample_rate": spec.sample_rate,
            "channels": spec.channels,
            "extra_args": list(spec.extra_args),
        },
        "metadata": sorted((str(k), str(v)) for k, v in metadata.items()),
        "ffmpeg_build": ffmpeg_build,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def can_reuse_audio(
    dest: Path,
    digest: str | None,
    previous_files: Mapping[str, Any],
    previous_inputs: Mapping[str, str] | None,
    previous_ctimes: Mapping[str, int] | None,
) -> bool:
    """Whether *dest* on disk still matches the recorded input digest and file stamp."""
    if digest is None or previous_inputs is None:
        return False
    if previous_inputs.get(dest.name) != digest:
        return False
    expected_stamp = previous_files.get(dest.name)
    if expected_stamp is None:
        return False
    try:
        if dest.is_symlink() or not dest.is_file():
            return False
        current_stamp = file_stamp(dest)
    except OSError:
        return False
    if list(current_stamp.content) != expected_stamp:
        return False
    if previous_ctimes is not None:
        expected_ctime = previous_ctimes.get(dest.name)
        if expected_ctime is not None and current_stamp.ctime_ns != expected_ctime:
            return False
    return True


def read_export_render(project: EpisodeProject) -> dict[str, Any] | None:
    """The valid record, or None when it is missing, unreadable, malformed or of another version."""
    try:
        record = load_json_object(export_render_path(project))
    except (ValueError, RecursionError):
        return None
    if record is None:
        return None
    version = record.get("version")
    if isinstance(version, bool) or version != RECORD_VERSION:
        return None
    if not isinstance(record.get("edit_head_id"), str):
        return None
    if not valid_stamps(record.get("files")):
        return None
    if "audio_inputs" in record and not _valid_audio_inputs(record["audio_inputs"]):
        record.pop("audio_inputs", None)
    if "audio_ctimes" in record and not _valid_audio_ctimes(record["audio_ctimes"]):
        record.pop("audio_ctimes", None)
        record.pop("audio_inputs", None)
    return record


def write_export_render(
    project: EpisodeProject,
    head: str,
    audio_paths: Iterable[Path],
    *,
    audio_inputs: Mapping[str, str] | None = None,
) -> None:
    """Record *head* and the size and mtime of each of *audio_paths*.

    Files an earlier export at the same head wrote, and that are still as it left them, stay.
    When *audio_inputs* is supplied, per-file input digests and ctimes are persisted alongside.
    """
    files: dict[str, list[int]] = {}
    ctimes: dict[str, int] = {}
    for path in audio_paths:
        stamp = file_stamp(path)
        files[path.name] = list(stamp.content)
        ctimes[path.name] = stamp.ctime_ns

    kept_inputs: dict[str, str] = {}
    if audio_inputs:
        for name in files:
            digest = audio_inputs.get(name)
            if isinstance(digest, str) and digest:
                kept_inputs[name] = digest

    previous = read_export_render(project)
    if previous is not None and previous["edit_head_id"] == head:
        prev_inputs = previous.get("audio_inputs") or {}
        prev_ctimes = previous.get("audio_ctimes") or {}
        for name, stamp in previous["files"].items():
            if name in files:
                continue
            try:
                kept = file_stamp(project.export_dir() / name)
            except OSError:
                continue
            if list(kept.content) != stamp:
                continue
            prev_ctime = prev_ctimes.get(name)
            if prev_ctime is not None and kept.ctime_ns != prev_ctime:
                continue
            files[name] = stamp
            ctimes[name] = kept.ctime_ns
            prev_digest = prev_inputs.get(name)
            if isinstance(prev_digest, str) and prev_digest:
                kept_inputs[name] = prev_digest

    payload: dict[str, Any] = {
        "version": RECORD_VERSION,
        "edit_head_id": head,
        "files": files,
    }
    if kept_inputs:
        payload["audio_inputs"] = kept_inputs
        payload["audio_ctimes"] = {name: ctimes[name] for name in kept_inputs if name in ctimes}
    target = export_render_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, payload)
