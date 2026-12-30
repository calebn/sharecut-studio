"""The export render record: which edit head and input digests the canonical audio was rendered from."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mastering import MasterQcLimits, MasterTarget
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
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import export_in_progress
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.process import IN_PROCESS_FFMPEG

RECORD_NAME = "export_render.json"
RECORD_VERSION = 1
EXPORT_AUDIO_REUSE_REV = 2

_SHA256_CACHE: BoundedCache[tuple[str, int, int, int], str] = BoundedCache(maxsize=64)

ExportCurrencyKind = Literal["running", "none", "unrecorded", "edited", "needs_redoing", "current"]


class NoExportError(CodedValueError):
    """The project has no recorded whole-episode export yet (HTTP 409)."""

    code = "no_export"


class StaleExportError(CodedValueError):
    """The recorded export is no longer current for edits or mastered.wav (HTTP 409)."""

    code = "stale_export"


class ExportRunningError(CodedValueError):
    """A whole-episode export is currently running (HTTP 409)."""

    code = "export_running"


@dataclass(frozen=True)
class ExportRenderEvidence:
    """Verified metadata of a current ``export_render.json`` record."""

    export_id: str
    finished_at: str
    edit_head_id: str
    applied_settings: Mapping[str, Any]
    mastered_sha256: str


@dataclass(frozen=True)
class ExportCurrencyStatus:
    """Detailed export currency classification for Listen links and Deliver status."""

    status: ExportCurrencyKind
    record: dict[str, Any] | None = None
    evidence: ExportRenderEvidence | None = None


def cached_file_sha256(path: Path) -> str | None:
    """Cached SHA-256 hex digest keyed by resolved path, size, mtime_ns and ctime_ns."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        stamp = file_stamp(resolved)
    except OSError:
        return None
    key = (str(resolved), stamp.size, stamp.mtime_ns, stamp.ctime_ns)
    cached = _SHA256_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        digest = sha256_file(resolved)
    except OSError:
        return None
    _SHA256_CACHE.put(key, digest)
    return digest


def _typed_recipe(value: object) -> object:
    if value is None:
        return ["null"]
    if type(value) in (bool, int, str):
        return [type(value).__name__, value]
    if type(value) is float and math.isfinite(value):
        return ["float", value.hex()]
    if isinstance(value, tuple):
        return ["tuple", [_typed_recipe(item) for item in value]]
    raise TypeError("Unsupported export settings evidence")


def build_settings_evidence_record(
    target_value: str | None,
    master_target: MasterTarget,
    limits: MasterQcLimits,
    formats: tuple[ExportFormatSpec, ...],
    format_names: Mapping[str, str],
    *,
    recipe_encoder: Callable[[object], object] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Compute canonical ``(basis, ExportSettingsRecord-dict)`` for export settings evidence."""
    master_values = tuple(asdict(master_target).values())
    limit_values = tuple(asdict(limits).values())
    if not all(math.isfinite(value) for value in (*master_values, *limit_values)):
        return None
    recipe = (
        target_value,
        master_values,
        limit_values,
        tuple(tuple(asdict(spec).values()) for spec in formats),
    )
    encode = _typed_recipe if recipe_encoder is None else recipe_encoder
    encoded = json.dumps(encode(recipe), ensure_ascii=True, separators=(",", ":"))
    basis = hashlib.sha256(b"sharecut.export-settings.v1\0" + encoded.encode("ascii")).hexdigest()
    record: dict[str, Any] = {
        "version": 1,
        "basis": basis,
        "target": target_value,
        "master_target": {
            "integrated_lufs": master_target.integrated_lufs,
            "true_peak_db": master_target.true_peak_db,
            "lra": master_target.lra,
        },
        "qc_limits": {
            "lufs_tolerance_lu": limits.lufs_tolerance_lu,
            "true_peak_tolerance_db": limits.true_peak_tolerance_db,
        },
        "audio_formats": [format_names.get(spec.ext, "other") for spec in formats],
    }
    return basis, record


def canonical_settings_record(
    defaults: EffectiveConfig, formats: tuple[ExportFormatSpec, ...]
) -> dict[str, Any] | None:
    """Build canonical ``applied_settings`` evidence record from *defaults* and *formats*."""
    fmt_names = {fmt: fmt for fmt in ("mp3", "m4a", "aac", "opus", "ogg", "flac", "wav")}
    try:
        built = build_settings_evidence_record(
            None,
            MasterTarget.from_defaults(defaults),
            MasterQcLimits.from_defaults(defaults),
            formats,
            fmt_names,
        )
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None
    return None if built is None else built[1]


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


def _valid_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _valid_applied_settings(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    version = value.get("version")
    if isinstance(version, bool) or version != 1:
        return False
    if not _valid_nonempty_str(value.get("basis")):
        return False
    master = value.get("master_target")
    qc = value.get("qc_limits")
    formats = value.get("audio_formats")
    if not isinstance(master, dict) or not all(
        _valid_number(master.get(key)) for key in ("integrated_lufs", "true_peak_db", "lra")
    ):
        return False
    if not isinstance(qc, dict) or not all(
        _valid_number(qc.get(key)) for key in ("lufs_tolerance_lu", "true_peak_tolerance_db")
    ):
        return False
    return isinstance(formats, list) and all(_valid_nonempty_str(fmt) for fmt in formats)


def read_export_render(project: EpisodeProject) -> dict[str, Any] | None:
    """The valid record, or None when it is missing, unreadable, malformed or of another version."""
    return read_export_render_in(project.artifacts_dir())


def read_export_render_in(artifacts: Path) -> dict[str, Any] | None:
    try:
        record = load_json_object(artifacts / RECORD_NAME)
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
    for key in ("export_id", "finished_at", "mastered_sha256"):
        if key in record and not _valid_nonempty_str(record[key]):
            record.pop(key, None)
    if "applied_settings" in record and not _valid_applied_settings(record["applied_settings"]):
        record.pop("applied_settings", None)
    return record


def write_export_render(
    project: EpisodeProject,
    head: str,
    audio_paths: Iterable[Path],
    *,
    audio_inputs: Mapping[str, str] | None = None,
    export_id: str | None = None,
    finished_at: str | None = None,
    applied_settings: Mapping[str, Any] | None = None,
    mastered_sha256: str | None = None,
) -> None:
    """Record *head* and the size and mtime of each of *audio_paths*.

    Files an earlier export at the same head wrote, and that are still as it left them, stay.
    When *audio_inputs* is supplied, per-file input digests and ctimes are persisted alongside.
    Whole-episode exports also record ``export_id``, ``finished_at``, ``applied_settings`` and
    ``mastered_sha256`` so Listen links and Deliver currency can verify the export.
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
    if previous is not None and (
        previous["edit_head_id"] == head
        or (
            head == project.history.edit_head_id()
            and edit_head_matches_record(project, previous["edit_head_id"])
        )
    ):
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
    if export_id is not None:
        payload["export_id"] = export_id
    if finished_at is not None:
        payload["finished_at"] = finished_at
    if applied_settings is not None:
        payload["applied_settings"] = dict(applied_settings)
    if mastered_sha256 is not None:
        payload["mastered_sha256"] = mastered_sha256
    if kept_inputs:
        payload["audio_inputs"] = kept_inputs
        payload["audio_ctimes"] = {name: ctimes[name] for name in kept_inputs if name in ctimes}
    target = export_render_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, payload)


def edit_head_matches_record(project: EpisodeProject, recorded_head: str) -> bool:
    """Whether *project* still holds what it exported at *recorded_head*."""
    return project.history.same_export(recorded_head)


def _record_evidence(record: Mapping[str, Any]) -> ExportRenderEvidence | None:
    export_id = record.get("export_id")
    finished_at = record.get("finished_at")
    applied_settings = record.get("applied_settings")
    mastered_sha256 = record.get("mastered_sha256")
    edit_head = record.get("edit_head_id")
    if (
        not _valid_nonempty_str(export_id)
        or not _valid_nonempty_str(finished_at)
        or not _valid_applied_settings(applied_settings)
        or not _valid_nonempty_str(mastered_sha256)
        or not isinstance(edit_head, str)
    ):
        return None
    assert isinstance(export_id, str)
    assert isinstance(finished_at, str)
    assert isinstance(applied_settings, Mapping)
    assert isinstance(mastered_sha256, str)
    return ExportRenderEvidence(
        export_id=export_id,
        finished_at=finished_at,
        edit_head_id=edit_head,
        applied_settings=applied_settings,
        mastered_sha256=mastered_sha256,
    )


def inspect_export_currency(
    project: EpisodeProject, *, running: bool | None = None
) -> ExportCurrencyStatus:
    """Inspect whether *project*'s latest whole-episode export matches live edits and ``mastered.wav``."""
    is_running = export_in_progress(project.workspace_path()) if running is None else running
    if is_running:
        return ExportCurrencyStatus(status="running", record=read_export_render(project))
    record = read_export_render(project)
    if record is None:
        return ExportCurrencyStatus(status="none")
    evidence = _record_evidence(record)
    if evidence is None:
        return ExportCurrencyStatus(status="unrecorded", record=record)
    if not edit_head_matches_record(project, evidence.edit_head_id):
        return ExportCurrencyStatus(status="edited", record=record, evidence=evidence)
    current_master = cached_file_sha256(mastered_path(project))
    if current_master != evidence.mastered_sha256:
        return ExportCurrencyStatus(status="needs_redoing", record=record, evidence=evidence)
    return ExportCurrencyStatus(status="current", record=record, evidence=evidence)


def export_is_current(project: EpisodeProject, *, running: bool | None = None) -> bool:
    """Whether *project* has a complete, unedited export whose ``mastered.wav`` still matches."""
    return inspect_export_currency(project, running=running).status == "current"


def require_current_export(
    project: EpisodeProject, *, running: bool | None = None
) -> ExportRenderEvidence:
    """Return the verified current export metadata or raise ``no_export`` / ``stale_export`` / ``export_running``."""
    state = inspect_export_currency(project, running=running)
    if state.status == "running":
        raise ExportRunningError(
            "Exporting now. Wait for the export to finish, then make the link."
        )
    if state.status in ("none", "unrecorded"):
        raise NoExportError("There is no export yet. Export the episode first, then make the link.")
    if state.status in ("edited", "needs_redoing"):
        raise StaleExportError("The export needs redoing. Export again, then make the link.")
    assert state.evidence is not None
    return state.evidence
