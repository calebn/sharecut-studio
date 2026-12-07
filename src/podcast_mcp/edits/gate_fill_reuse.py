"""Cross-run per-track reuse for ``fill_gate_holes`` via ``artifacts/gate_fill/reuse.json`` (#2890).

``plan_gate_fill`` is a pure function of the track's id, ``fade_ms``, the FFmpeg build, the
track's media file, and (when configured) the track's recorded room-tone bed and VAD
availability. When all of those inputs match a previous run and the written FLAC fill (when
any) still exists on disk with its recorded file stamp, rerunning ``fill_gate_holes`` reuses
the cached ``GateFillResult`` per track without decoding audio or calling ``plan_gate_fill``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Literal, TypeGuard

from pydantic import ValidationError

from podcast_mcp.edits.pipeline_restorers import apply_and_archive_gate_fill
from podcast_mcp.engines import gate_fill as _gate_fill
from podcast_mcp.engines import room_tone as _room_tone
from podcast_mcp.engines.gate_fill import GateFillResult
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject, GateFill, Track, TrackRole
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

GATE_FILL_REUSE_VERSION = 1
# Bump whenever plan_gate_fill, detect_gate_holes, FILL_SOURCES, or _write_fill changes what
# it produces from the same inputs, so older sidecars never skip a run of the new logic.
ALGO_VERSION = 2

_NUMERIC_GATE_FILL_FIELDS = (
    "media_size",
    "media_mtime_ns",
    "holes",
    "filled_sec",
    "level_db",
    "noise_db",
    "fade_ms",
    "audio_stream",
)


def reuse_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/gate_fill/reuse.json``, alongside the generated gate-fill FLAC files."""
    return project.artifacts_dir() / "gate_fill" / "reuse.json"


def _has_workspace_symlink(project: EpisodeProject, stored: str) -> bool:
    """True when *stored* or any path segment inside the workspace is a symlink."""
    raw = Path(stored).expanduser()
    ws_raw = project.workspace_path().expanduser()
    if raw.is_absolute():
        if raw.is_symlink():
            return True
        ws_resolved = ws_raw.resolve()
        rel: Path | None = None
        for base in (ws_raw, ws_resolved):
            try:
                rel = raw.relative_to(base)
                break
            except ValueError:
                continue
        if rel is None:
            return False
        cur = ws_resolved
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                return True
        return False

    cur = ws_raw
    for part in raw.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if part != ".." and cur.is_symlink():
            return True
    return False


def _resolve_regular_file(project: EpisodeProject, stored: str) -> tuple[Path, FileStamp] | None:
    """Resolve *stored* under the workspace and return ``(path, stamp)`` for a regular non-symlink file."""
    try:
        if _has_workspace_symlink(project, stored):
            return None
        resolved = resolve_under_workspace(project, stored)
        if resolved.is_symlink() or not resolved.is_file():
            return None
        return resolved, file_stamp(resolved)
    except (OSError, ValueError):
        return None


def _ffmpeg_id() -> tuple[object, ...] | None:
    """The FFmpeg build used for decoding, probing, and encoding, or None if unavailable."""
    try:
        return ffmpeg_build_id()
    except (FFmpegPairResolutionError, OSError):
        return None


def _room_tone_inputs(
    project: EpisodeProject, track: Track
) -> dict[str, Any] | Literal[False] | None:
    """Inputs read by ``_room_tone_bed`` for *track*; returns ``False`` if a referenced bed cannot resolve."""
    if track.room_tone is None:
        return None
    bed_sec = float(track.room_tone.duration_sec or 0.0)
    source = project.source_by_id(_room_tone.room_tone_source_id(track.id))
    room_tone_dump = track.room_tone.model_dump(mode="json")
    source_dump = source.model_dump(mode="json") if source is not None else None
    if bed_sec <= 0 or source is None:
        return {
            "room_tone": room_tone_dump,
            "source": source_dump,
            "bed_stamp": None,
        }
    resolved_bed = _resolve_regular_file(project, source.path)
    if resolved_bed is None:
        return False
    _, bed_stamp = resolved_bed
    return {
        "room_tone": room_tone_dump,
        "source": source_dump,
        "bed_stamp": list(bed_stamp),
        "vad_available": not _room_tone._voice_detector_missing(),
    }


def _digest(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gate_fill_track_input_key(project: EpisodeProject, track: Track, *, fade_ms: int) -> str | None:
    """Digest of every input ``plan_gate_fill`` reads for *track*, or None when unresolvable.

    Fail closed (return None) when ``track.media`` or any referenced room-tone bed file is
    missing, a symlink, or resolves outside the workspace.
    """
    if track.media is None:
        return None
    resolved_media = _resolve_regular_file(project, track.media.path)
    if resolved_media is None:
        return None
    _, media_stamp = resolved_media

    room_tone = _room_tone_inputs(project, track)
    if room_tone is False:
        return None

    ffmpeg_build = _ffmpeg_id()
    payload: dict[str, Any] = {
        "algo": ALGO_VERSION,
        "track_id": track.id,
        "fade_ms": fade_ms,
        "ffmpeg_build": list(ffmpeg_build) if ffmpeg_build is not None else None,
        "media_path": track.media.path,
        "media_stamp": list(media_stamp),
        "room_tone": room_tone,
    }
    return _digest(payload)


def _is_non_bool_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_fill_stamp(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(_is_non_bool_int(item) and item >= 0 for item in value)
    )


def _stamp_triplet(stamp: FileStamp) -> list[int]:
    return [stamp.size, stamp.mtime_ns, stamp.ctime_ns]


def _load_reuse_tracks(project: EpisodeProject) -> dict[str, Any] | None:
    """Load the ``tracks`` map from ``reuse.json`` if valid and version-matched, else None."""
    try:
        data = load_json_object(reuse_sidecar_path(project))
    except (ValueError, OSError):
        return None
    if not data:
        return None
    version = data.get("version")
    if not _is_non_bool_int(version) or version != GATE_FILL_REUSE_VERSION:
        return None
    tracks = data.get("tracks")
    if not isinstance(tracks, dict):
        return None
    return tracks


def _lookup_track_reuse(
    project: EpisodeProject,
    track: Track,
    *,
    fade_ms: int,
    input_key: str | None,
    cached_tracks: dict[str, Any] | None,
) -> GateFillResult | None:
    """Return a verified cached ``GateFillResult`` for *track*, or None on miss/corruption."""
    if input_key is None or cached_tracks is None or track.media is None:
        return None
    entry = cached_tracks.get(track.id)
    if not isinstance(entry, dict):
        return None
    stored_key = entry.get("input_key")
    if not isinstance(stored_key, str) or stored_key != input_key:
        return None

    holes = entry.get("holes")
    if not _is_non_bool_int(holes) or holes < 0:
        return None
    reason = entry.get("reason")
    if reason is not None and not isinstance(reason, str):
        return None
    basis = entry.get("basis")
    if basis is not None and not isinstance(basis, str):
        return None

    raw_fill = entry.get("fill")
    raw_fill_stamp = entry.get("fill_stamp")
    if raw_fill is None:
        if raw_fill_stamp is not None:
            return None
        return GateFillResult(
            track_id=track.id,
            fill=None,
            holes=holes,
            reason=reason,
            basis=basis,
        )

    if not isinstance(raw_fill, dict) or not _is_valid_fill_stamp(raw_fill_stamp):
        return None
    if any(isinstance(raw_fill.get(field), bool) for field in _NUMERIC_GATE_FILL_FIELDS):
        return None
    try:
        fill = GateFill.model_validate(raw_fill)
    except (ValidationError, ValueError, TypeError):
        return None

    if fill.fade_ms != fade_ms or fill.holes != holes:
        return None

    resolved_media = _resolve_regular_file(project, track.media.path)
    if resolved_media is None:
        return None
    _, media_stamp = resolved_media
    if fill.media_size != media_stamp.size or fill.media_mtime_ns != media_stamp.mtime_ns:
        return None

    resolved_fill = _resolve_regular_file(project, fill.path)
    if resolved_fill is None:
        return None
    fill_path, fill_stamp = resolved_fill
    try:
        gate_fill_dir = (project.artifacts_dir() / "gate_fill").resolve()
        if not fill_path.is_relative_to(gate_fill_dir):
            return None
    except OSError:
        return None
    if _stamp_triplet(fill_stamp) != raw_fill_stamp:
        return None

    return GateFillResult(
        track_id=track.id,
        fill=fill,
        holes=holes,
        reason=reason,
        basis=basis,
    )


def _serialize_entry(
    project: EpisodeProject,
    track: Track,
    *,
    fade_ms: int,
    input_key: str | None,
    result: GateFillResult,
) -> dict[str, Any] | None:
    """Serialize one track's verified outcome for ``reuse.json``, or None if uncacheable."""
    if input_key is None or result.reason == "media changed while read":
        return None
    if gate_fill_track_input_key(project, track, fade_ms=fade_ms) != input_key:
        return None
    if result.fill is not None:
        resolved_fill = _resolve_regular_file(project, result.fill.path)
        if resolved_fill is None:
            return None
        _, fill_stamp = resolved_fill
        serialized_fill: dict[str, Any] | None = result.fill.model_dump(mode="json")
        serialized_stamp: list[int] | None = _stamp_triplet(fill_stamp)
    else:
        serialized_fill = None
        serialized_stamp = None
    return {
        "input_key": input_key,
        "holes": result.holes,
        "reason": result.reason,
        "basis": result.basis,
        "fill": serialized_fill,
        "fill_stamp": serialized_stamp,
    }


def _forget_reuse_sidecar(project: EpisodeProject) -> None:
    try:
        reuse_sidecar_path(project).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove gate fill reuse sidecar: %s", exc)


def fill_gate_holes_with_reuse(project: EpisodeProject, defaults: dict[str, Any]) -> str:
    """Pipeline step ``fill_gate_holes`` with cross-run per-track reuse via ``reuse.json``."""
    mode, fade_ms = _gate_fill._config(defaults)
    tracks = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    if mode == "off":
        cleared = [t.id for t in tracks if t.gate_fill is not None]
        apply_and_archive_gate_fill(project, [(t, None) for t in tracks], mode=mode)
        _forget_reuse_sidecar(project)
        return f"off (gate_fill.mode); cleared {len(cleared)} track(s)"

    cached_tracks = _load_reuse_tracks(project)
    planned: list[tuple[Track, str | None, GateFillResult]] = []
    with resolve_progress_task(
        "fill_gate_holes", "Filling gate holes", total=max(1, len(tracks)), prefer_parent=True
    ) as prog:
        prog.set_phase("measure", f"Measuring {len(tracks)} tracks…")
        for done, track in enumerate(tracks, start=1):
            input_key = gate_fill_track_input_key(project, track, fade_ms=fade_ms)
            result = _lookup_track_reuse(
                project,
                track,
                fade_ms=fade_ms,
                input_key=input_key,
                cached_tracks=cached_tracks,
            )
            if result is None:
                result = _gate_fill.plan_gate_fill(project, track, fade_ms=fade_ms)
            planned.append((track, input_key, result))
            prog.advance(1, message=f"Measured {track.id} ({done}/{len(tracks)})")

    # Applied once every track is measured: a failure mid-loop changes no track or sidecar.
    apply_and_archive_gate_fill(
        project, [(track, result.fill) for track, _, result in planned], mode=mode
    )

    next_tracks: dict[str, Any] = {}
    for track, input_key, result in planned:
        serialized = _serialize_entry(
            project,
            track,
            fade_ms=fade_ms,
            input_key=input_key,
            result=result,
        )
        if serialized is not None:
            next_tracks[track.id] = serialized

    if cached_tracks != next_tracks:
        sidecar = reuse_sidecar_path(project)
        try:
            write_json_atomic(
                sidecar,
                {"version": GATE_FILL_REUSE_VERSION, "tracks": next_tracks},
            )
        except OSError as exc:
            log.warning("could not write gate fill reuse sidecar: %s", exc)

    return "; ".join(result.describe() for _, _, result in planned) or "no dialogue tracks"
