"""Shared path-containment, duration, and framing helpers for video export services."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_plan_layers import MAX_SHOT_CAMERAS
from podcast_mcp.models import EpisodeProject, SourceRecording
from podcast_mcp.models.video import Aspect, Camera, FrameBox, crop_for
from podcast_mcp.services.media._video_file_check import file_quick_fp
from podcast_mcp.services.media.storage_restore import empty_claim
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_within

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _invalid(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _unwrap_file_uri(raw: str, label: str) -> str:
    if _CTRL_RE.search(raw) or not (cleaned := raw.strip()):
        raise _invalid(f"{label} must be a non-empty path without control chars.", "invalid_path")
    parsed = urlsplit(cleaned)
    if parsed.scheme and len(parsed.scheme) > 1:
        if parsed.scheme.lower() != "file":
            raise _invalid(f"{label} uses an unsupported URI scheme.", "invalid_path")
        bad = (
            not cleaned.lower().startswith("file://")
            or parsed.netloc not in ("", "localhost")
            or not parsed.path.startswith("/")
            or bool(parsed.query)
            or bool(parsed.fragment)
        )
        if bad:
            raise _invalid(f"{label} rejects opaque or relative file: URI.", "invalid_path")
        return unquote(parsed.path)
    return cleaned


def _no_symlinks(base: Path, parts: tuple[str, ...], label: str) -> None:
    cur = base
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise _invalid(f"{label} must not traverse a symbolic link.", "invalid_path")


def _resolve_contained_path(
    ws_root: Path, candidate: Path | str, *, sub_rel: Path | None = None, label: str = "path"
) -> Path:
    if not isinstance(candidate, str | Path):
        raise _invalid(f"{label} must be a path.", "invalid_path")
    raw_path = Path(_unwrap_file_uri(str(candidate), label)).expanduser()
    if ".." in raw_path.parts:
        raise _invalid(f"{label} must not contain '..' segments.", "invalid_path")
    ws_res, ws_raw = ws_root.expanduser().resolve(), ws_root.expanduser()
    if sub_rel is not None:
        _no_symlinks(ws_res, sub_rel.parts, label)
        allowed, raw_allowed = ws_res / sub_rel, ws_raw / sub_rel
    else:
        allowed, raw_allowed = ws_res, ws_raw
    try:
        resolved = resolve_within(allowed, str(raw_path))
    except ValueError as exc:
        raise _invalid(f"{label} escapes its allowed folder.", "invalid_path") from exc
    if resolved == allowed or resolved.is_dir():
        raise _invalid(f"{label} must point to a file inside its allowed folder.", "invalid_path")
    if not raw_path.is_absolute():
        _no_symlinks(allowed, raw_path.parts, label)
    else:
        for base in (allowed, raw_allowed):
            try:
                rel = raw_path.relative_to(base)
            except ValueError:
                continue
            _no_symlinks(allowed, rel.parts, label)
            break
        else:
            raise _invalid(f"{label} must not traverse a symbolic link.", "invalid_path")
    return resolved


def camera_source_path(ws_root: Path, source: SourceRecording, camera_id: str) -> Path:
    """The file of a camera source, wherever its import left it.

    It has to be the file that was imported, by its fingerprint. An original kept in place
    (storage mode ``reference``) sits outside the project folder, so a project from someone
    else can't put another file of this computer into a video.
    """
    label = f"camera {camera_id}"
    storage = source.storage
    path = Path(source.path)
    if storage is None or storage.mode != "reference" or not path.is_absolute():
        resolved = _resolve_contained_path(ws_root, source.path, label=label)
        freed = storage is not None and storage.remote is not None and storage.remote.released
        try:
            if resolved.is_file() and not (freed and empty_claim(resolved)):
                if storage is None or storage.quick_fp is None:
                    return resolved
                return _require_imported(resolved, storage.quick_fp, label)
        except OSError as exc:
            raise _invalid(f"The file of {label} can't be read.", "missing_media") from exc
        if freed:
            raise _invalid(
                f"The original of {label} is only in your bucket. Get originals back in Storage, "
                "or run: podcast storage restore-local PROJECT",
                "source_released",
            )
        raise _invalid(f"Camera {camera_id!r} media file is absent on disk.", "missing_media")
    try:
        if ".." in path.parts or path.is_symlink() or not path.is_file():
            raise _invalid(
                f"The original of {label} is not where it was imported from.", "missing_media"
            )
        return _require_imported(path, storage.quick_fp, label)
    except OSError as exc:
        raise _invalid(f"The original of {label} can't be read.", "missing_media") from exc


def _require_imported(path: Path, quick_fp: str | None, label: str) -> Path:
    if file_quick_fp(path) != quick_fp:
        raise _invalid(
            f"The original of {label} changed since it was imported. Press Use changed file in "
            "Cameras if it is the same recording, or find the original there.",
            "missing_media",
        )
    return path


def _episode_duration_sec(project: EpisodeProject) -> float:
    declared = project.timeline.duration_sec
    if declared is not None and math.isfinite(declared) and declared > 0.0:
        return float(declared)
    if project.timeline.program.shots:
        return float(max(s.end for s in project.timeline.program.shots))
    if (heard := timeline_duration_sec(project)) > 0.0:
        return heard
    durs = [
        float(d)
        for cam in project.timeline.cameras
        for m in cam.media
        if (s := project.source_by_id(m.source_id)) is not None
        and (d := s.duration_sec or (s.video.duration_sec if s.video else None)) is not None
        and d > 0.0
    ]
    return max(durs) if durs else 0.0


def _master_audio_file(ws_root: Path, master: Path | str, *, strict: bool = False) -> Path | None:
    """The master a caller named, or None when it isn't on disk (*strict* raises)."""
    p = _resolve_contained_path(ws_root, master, label="master_audio_path")
    if p.is_file():
        return p
    if strict:
        raise _invalid("Master audio file is absent on disk.", "missing_media")
    return None


def resolve_frame_box(
    framing: Mapping[Aspect, FrameBox] | None, aspect: str, camera: Camera | None = None
) -> FrameBox | None:
    """The crop a shot or an overlay shows at *aspect*: its own, or its camera's."""
    own = crop_for(framing, aspect)
    return own if own is not None or camera is None else camera.crop_for(aspect)


def _framing_key(
    framing: Mapping[Aspect, FrameBox] | None, aspect: str, camera: Camera | None = None
) -> str:
    c = resolve_frame_box(framing, aspect, camera)
    if c is None:
        return ""
    return f"{c.aspect}:whole" if c.whole else f"{c.aspect}:{c.cx:.4f}:{c.cy:.4f}:{c.zoom:.4f}"


def normalize_shot_cameras(
    cam_id: str, also: Sequence[str], *, max_cameras: int = MAX_SHOT_CAMERAS
) -> tuple[str, ...]:
    """Return ordered unique non-blank camera IDs for a shot, capped at ``max_cameras``."""
    ordered: list[str] = [cam_id]
    for cid in also:
        if isinstance(cid, str) and (clean := cid.strip()) and clean not in ordered:
            ordered.append(clean)
            if len(ordered) == max_cameras:
                break
    return tuple(ordered)
