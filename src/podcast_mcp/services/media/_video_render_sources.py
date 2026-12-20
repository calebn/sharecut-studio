"""Camera-source, SessionTimeline slice, multicam partition, and cache helpers (VID-11)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import (
    _master_audio_file,
    _resolve_contained_path,
)
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.engines import video_export_orchestrator as _vo
    from podcast_mcp.services.media.video_export import SocialVideoClipPlanResult

_CACHE_DIR_RE = re.compile(
    r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})*\Z"
)
_WINDOW_EPS = 1e-9
_PTS_CONT_TOL_SEC = 1e-3


@dataclass(frozen=True)
class ResolvedSlice:
    """One contiguous shot sub-span resolved to its camera media file and source PTS."""

    chunk: _vp.ExportChunk
    src_file: Path
    source_id: str
    source_start_sec: float | None


def validate_cache_dir_rel(cache_dir_rel: str) -> str:
    """Validate and return a safe workspace-relative chunk cache directory path."""
    if (
        not isinstance(cache_dir_rel, str)
        or not _CACHE_DIR_RE.fullmatch(cache_dir_rel)
        or any(seg in {".", ".."} for seg in cache_dir_rel.split("/"))
    ):
        raise CodedValueError(
            "cache_dir_rel must be a safe relative directory path.", code="invalid_path"
        )
    return cache_dir_rel


def concat_line(chunk_path: Path) -> str:
    """Format one single-quoted FFmpeg concat demuxer line for *chunk_path*."""
    escaped = chunk_path.resolve().as_posix().replace("'", "'\\''")
    return f"file '{escaped}'\n"


def resolve_camera_sources(ws: ProjectWorkspace, ws_root: Path) -> Mapping[str, Path]:
    """Validate and map every camera media ``source_id`` to its contained file path."""
    sources: dict[str, Path] = {}
    for cam in ws.project.timeline.cameras:
        if not cam.media:
            raise CodedValueError(
                f"Camera {cam.id!r} has no media for render.", code="missing_media"
            )
        for media in cam.media:
            if media.source_id in sources:
                continue
            src = ws.project.source_by_id(media.source_id)
            if src is None:
                raise CodedValueError(
                    f"Camera source {media.source_id!r} is missing.", code="missing_media"
                )
            resolved = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
            if not resolved.is_file():
                raise CodedValueError(
                    f"Camera {cam.id!r} source file is absent on disk.", code="missing_media"
                )
            sources[media.source_id] = resolved
    return sources


def resolve_master_audio(
    ws: ProjectWorkspace,
    ws_root: Path,
    master_audio_path: Path | str | None,
    *,
    require_master_audio: bool,
) -> Path | None:
    """Resolve explicit or default master audio mix file if present or required."""
    if master_audio_path is not None:
        return _master_audio_file(ws.project, ws_root, master_audio_path, strict=True)
    resolved = _master_audio_file(ws.project, ws_root, None, strict=False)
    if resolved is None and require_master_audio:
        raise CodedValueError(
            "Master audio mix is absent on disk; render mix before video export.",
            code="missing_media",
        )
    return resolved


def resolve_camera_source_pts(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    camera_id: str,
    start_sec: float,
    fallback_source_id: str | None = None,
) -> tuple[Path, str, float | None]:
    """Resolve camera media path, source_id, and container-relative source PTS."""
    cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    if cam is not None:
        frame = timeline.camera_frame_at(cam.id, start_sec)
        if isinstance(frame, CameraFrame):
            media = next((m for m in cam.media if m.id == frame.media_id), None)
            if media is not None and media.source_id in sources:
                src_obj = project.source_by_id(media.source_id)
                base_pts = (
                    src_obj.video.start_pts_sec
                    if src_obj is not None and src_obj.video is not None
                    else 0.0
                )
                return (
                    sources[media.source_id],
                    media.source_id,
                    max(0.0, float(frame.pts_sec) - base_pts),
                )
        if fallback_source_id is not None and fallback_source_id in sources:
            return sources[fallback_source_id], fallback_source_id, None
        if cam.media and cam.media[0].source_id in sources:
            sid = cam.media[0].source_id
            return sources[sid], sid, None
    if fallback_source_id is not None and fallback_source_id in sources:
        return sources[fallback_source_id], fallback_source_id, None
    first_sid, first_path = next(iter(sources.items()))
    return first_path, first_sid, None


def _fill_shot_gaps(
    ordered_windows: Sequence[tuple[str, str | None, float, float]],
    w_start: float,
    w_end: float,
    fallback_cam: tuple[str, str | None],
) -> list[tuple[str, str | None, float, float]]:
    fb_cam_id, fb_sid = fallback_cam
    out: list[tuple[str, str | None, float, float]] = []
    cursor = w_start
    for cam_id, sid, raw_s0, raw_s1 in ordered_windows:
        if raw_s1 <= cursor + _WINDOW_EPS or raw_s0 >= w_end - _WINDOW_EPS:
            continue
        s0 = max(cursor, raw_s0)
        s1 = min(w_end, raw_s1)
        if s0 > cursor + _WINDOW_EPS:
            out.append((fb_cam_id, fb_sid, cursor, s0))
        if s1 > s0 + _WINDOW_EPS:
            out.append((cam_id, sid, s0, s1))
            cursor = s1
    if cursor < w_end - _WINDOW_EPS or not out:
        out.append((fb_cam_id, fb_sid, cursor, w_end))
    return out


def _slices_continuous(prev: ResolvedSlice, cur: ResolvedSlice) -> bool:
    if prev.src_file != cur.src_file or prev.source_id != cur.source_id:
        return False
    if prev.source_start_sec is None and cur.source_start_sec is None:
        return True
    if prev.source_start_sec is None or cur.source_start_sec is None:
        return False
    expected_next = prev.source_start_sec + prev.chunk.duration_sec
    return abs(expected_next - cur.source_start_sec) <= _PTS_CONT_TOL_SEC


def _coalesce_slices(slices: Sequence[ResolvedSlice]) -> tuple[ResolvedSlice, ...]:
    merged: list[ResolvedSlice] = []
    for sl in slices:
        if merged and _slices_continuous(merged[-1], sl):
            prev = merged[-1]
            combined = replace(
                prev.chunk,
                end_frame=sl.chunk.end_frame,
                frame_count=prev.chunk.frame_count + sl.chunk.frame_count,
                end_sec=sl.chunk.end_sec,
                duration_sec=prev.chunk.duration_sec + sl.chunk.duration_sec,
            )
            merged[-1] = replace(prev, chunk=combined)
        else:
            merged.append(sl)
    return tuple(replace(sl, chunk=replace(sl.chunk, index=idx)) for idx, sl in enumerate(merged))


def _build_resolved_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    windows: Sequence[tuple[str, str | None, float, float]],
    base_spec: tuple[float, int, _vp.FrameRate, str],
) -> tuple[ResolvedSlice, ...]:
    base_start, base_frames, fps, chunk_hash = base_spec
    origin_f = round(base_start * fps.fps)
    slices: list[ResolvedSlice] = []
    consumed_f = 0
    last_idx = len(windows) - 1
    for idx, (cam_id, fb_sid, _s0, s1) in enumerate(windows):
        rel_end_f = (
            base_frames
            if idx == last_idx
            else min(base_frames, round(Fraction(str(s1 - base_start)) * fps.fraction))
        )
        nf = rel_end_f - consumed_f
        if nf <= 0:
            continue
        q_s0 = base_start + float(Fraction(consumed_f, 1) / fps.fraction)
        q_dur = float(Fraction(nf, 1) / fps.fraction)
        q_s1 = q_s0 + q_dur
        chunk = _vp.ExportChunk(
            index=len(slices),
            start_frame=origin_f + consumed_f,
            end_frame=origin_f + rel_end_f,
            frame_count=nf,
            start_sec=q_s0,
            end_sec=q_s1,
            duration_sec=q_dur,
            chunk_hash=chunk_hash,
        )
        consumed_f = rel_end_f
        path, sid, pts = resolve_camera_source_pts(
            project,
            sources,
            timeline,
            cam_id,
            q_s0,
            fallback_source_id=fb_sid,
        )
        if pts is None and _s0 > q_s0:
            path, sid, pts = resolve_camera_source_pts(
                project,
                sources,
                timeline,
                cam_id,
                _s0,
                fallback_source_id=fb_sid,
            )
        slices.append(
            ResolvedSlice(chunk=chunk, src_file=path, source_id=sid, source_start_sec=pts)
        )
    return _coalesce_slices(slices)


def resolve_chunk_shot_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    spec: _vo.ExportChunkSpec,
    entry: _vo.IncrementalChunkEntry,
) -> tuple[ResolvedSlice, ...]:
    """Fill gaps, clamp overlaps, quantize to CFR frames, and resolve *spec* slices."""
    cams = project.timeline.cameras
    sp0 = spec.shot_spans[0]
    fb_cam = (cams[0].id, sp0.source_id) if cams else (sp0.camera_id, sp0.source_id)
    ordered = sorted(
        (
            (sp.camera_id, sp.source_id, sp.source_start_sec, sp.source_end_sec)
            for sp in spec.shot_spans
        ),
        key=lambda item: (item[2], item[3], item[0]),
    )
    windows = _fill_shot_gaps(ordered, entry.start_sec, entry.end_sec, fb_cam)
    return _build_resolved_slices(
        project,
        sources,
        timeline,
        windows,
        (entry.start_sec, entry.frame_count, spec.fps, entry.chunk_hash),
    )


def resolve_social_shot_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    clip_plan: SocialVideoClipPlanResult,
    fps: _vp.FrameRate,
) -> tuple[ResolvedSlice, ...]:
    """Partition `[clip_plan.start_sec, clip_plan.end_sec]` across shots on the CFR grid."""
    cams = project.timeline.cameras
    fb_cam = (cams[0].id if cams else "", None)
    ordered = [
        (sh.cam, None, sh.start, sh.end)
        for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id))
    ]
    windows = _fill_shot_gaps(ordered, clip_plan.start_sec, clip_plan.end_sec, fb_cam)
    total_nf = max(1, round(Fraction(str(clip_plan.duration_sec)) * fps.fraction))
    chunk_hash = str(clip_plan.plan.sidecar.get("subplan_hash", "0" * 64))
    return _build_resolved_slices(
        project,
        sources,
        timeline,
        windows,
        (clip_plan.start_sec, total_nf, fps, chunk_hash),
    )


def chunk_sync_cache_key(base_hash: str, slices: Sequence[ResolvedSlice]) -> str:
    """Fold resolved camera source ids and sync PTS offsets into the chunk cache key."""
    parts = "|".join(
        f"{sl.source_id}:{'' if sl.source_start_sec is None else f'{round(sl.source_start_sec, 6):.6f}'}"
        f"@{sl.chunk.start_sec:.6f}-{sl.chunk.end_sec:.6f}"
        for sl in slices
    )
    return hashlib.sha256(f"{base_hash}\0{parts}".encode()).hexdigest()
