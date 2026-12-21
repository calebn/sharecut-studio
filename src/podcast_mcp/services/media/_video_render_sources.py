"""Camera-source, SessionTimeline camera_spans, multicam partition, and cache helpers (VID-11)."""

from __future__ import annotations

import hashlib
import itertools
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.camera_frame import CameraSpan, HoleSpan
from podcast_mcp.engines.ffmpeg.video_args import ChunkSourceMode
from podcast_mcp.engines.ffmpeg.video_composite_args import (
    CompositeTileRect,
    compute_composite_tile_rects,
    compute_tile_cover_crop,
)
from podcast_mcp.engines.session_timeline import SessionTimeline, SourceSec
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.engines.video_reframe import PixelCrop
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_pieces import camera_lead_track_id
from podcast_mcp.services.media.video_export import (
    _master_audio_file,
    _resolve_contained_path,
    normalize_shot_cameras,
    resolve_frame_box,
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

_SpanOrHole = CameraSpan | HoleSpan | None
_ExpandedEntry = tuple[tuple[str, ...], str | None, tuple[_SpanOrHole, ...], float, float]


@dataclass(frozen=True)
class CompositeTileSlice:
    """One camera tile resolved inside a composite (2-up/3-up/4-up) slice."""

    camera_id: str
    src_file: Path | None
    source_id: str
    source_start_sec: float | None
    source_mode: ChunkSourceMode = "play"
    source_dims: tuple[int, int] | None = None
    crop: PixelCrop | None = None


@dataclass(frozen=True)
class ResolvedSlice:
    """One contiguous camera sub-span resolved to its media file and source PTS."""

    chunk: _vp.ExportChunk
    src_file: Path
    source_id: str
    source_start_sec: float | None
    source_mode: ChunkSourceMode = "play"
    tiles: tuple[CompositeTileSlice, ...] = ()
    crop: PixelCrop | None = None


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


def _fallback_camera_source(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    camera_id: str,
    fallback_source_id: str | None = None,
) -> tuple[Path, str, float | None]:
    cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    if cam is not None:
        if fallback_source_id is not None and fallback_source_id in sources:
            return sources[fallback_source_id], fallback_source_id, None
        if cam.media and cam.media[0].source_id in sources:
            sid = cam.media[0].source_id
            return sources[sid], sid, None
    if fallback_source_id is not None and fallback_source_id in sources:
        return sources[fallback_source_id], fallback_source_id, None
    first = next(iter(sources.items()), None)
    if first is None:
        raise CodedValueError(
            "No camera media sources are available for video render.",
            code="missing_media",
        )
    first_sid, first_path = first
    return first_path, first_sid, None


def _slice_pts_from_span(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    cam_id: str,
    fb_sid: str | None,
    span_info: tuple[CameraSpan | HoleSpan | None, float],
) -> tuple[Path, str, float | None, ChunkSourceMode]:
    sp, q_s0 = span_info
    cam = next((c for c in project.timeline.cameras if c.id == cam_id), None)
    if isinstance(sp, CameraSpan) and cam is not None:
        media = next((m for m in cam.media if m.id == sp.media_id), None)
        if media is not None and media.source_id in sources:
            src_obj = project.source_by_id(media.source_id)
            base_pts = (
                src_obj.video.start_pts_sec
                if src_obj is not None and src_obj.video is not None
                else 0.0
            )
            sample_t = min(sp.timeline_end, max(q_s0, sp.timeline_start))
            mode: ChunkSourceMode = "hold" if sp.how == "hold" else "play"
            return (
                sources[media.source_id],
                media.source_id,
                max(0.0, float(sp.pts_at(sample_t)) - base_pts),
                mode,
            )
    if (
        isinstance(sp, HoleSpan)
        and sp.hole.reason != "unsynced"
        and cam is not None
        and any(row.usable for m in cam.media for row in m.sync)
    ):
        fb_path, fb_id, _pts = _fallback_camera_source(project, sources, cam_id, fb_sid)
        return fb_path, fb_id, None, "slate"
    fb_path, fb_id, pts = _fallback_camera_source(project, sources, cam_id, fb_sid)
    return fb_path, fb_id, pts, "play"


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


def _camera_source_dims(project: EpisodeProject, source_id: str) -> tuple[int, int] | None:
    src_obj = project.source_by_id(source_id)
    if src_obj is None or src_obj.video is None:
        return None
    return effective_display_dimensions(
        src_obj.video.width, src_obj.video.height, src_obj.video.rotation
    )


def _active_shot(project: EpisodeProject, cam_id: str, w0: float, w1: float) -> Shot | None:
    for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.cam == cam_id and sh.start < w1 - _WINDOW_EPS and sh.end > w0 + _WINDOW_EPS:
            return sh
    return None


def _unique_shot_cameras(
    project: EpisodeProject, cam_id: str, w0: float, w1: float
) -> tuple[str, ...]:
    sh = _active_shot(project, cam_id, w0, w1)
    return normalize_shot_cameras(cam_id, sh.also) if sh is not None else (cam_id,)


def _split_windows_by_shot_also(
    project: EpisodeProject,
    windows: Sequence[tuple[str, str | None, float, float]],
) -> list[tuple[tuple[str, ...], str | None, float, float]]:
    shots = project.timeline.program.shots
    if not any(sh.also for sh in shots):
        return [((cam_id,), fb_sid, s0, s1) for cam_id, fb_sid, s0, s1 in windows]
    out: list[tuple[tuple[str, ...], str | None, float, float]] = []
    for cam_id, fb_sid, s0, s1 in windows:
        cuts = {s0, s1}
        for sh in shots:
            if sh.cam == cam_id and sh.start < s1 - _WINDOW_EPS and sh.end > s0 + _WINDOW_EPS:
                if s0 + _WINDOW_EPS < sh.start < s1 - _WINDOW_EPS:
                    cuts.add(sh.start)
                if s0 + _WINDOW_EPS < sh.end < s1 - _WINDOW_EPS:
                    cuts.add(sh.end)
        ordered_cuts = sorted(cuts)
        for a, b in itertools.pairwise(ordered_cuts):
            if b > a + _WINDOW_EPS:
                out.append((_unique_shot_cameras(project, cam_id, a, b), fb_sid, a, b))
    return out


def _expand_camera_spans(
    project: EpisodeProject,
    timeline: SessionTimeline,
    windows: Sequence[tuple[str, str | None, float, float]],
) -> list[_ExpandedEntry]:
    known_cams = {c.id for c in project.timeline.cameras}
    cam_windows = _split_windows_by_shot_also(project, windows)
    expanded: list[_ExpandedEntry] = []
    for cam_ids, fb_sid, s0, s1 in cam_windows:
        if len(cam_ids) == 1:
            cid = cam_ids[0]
            if cid not in known_cams:
                expanded.append((cam_ids, fb_sid, (None,), s0, s1))
                continue
            kept = [
                sp
                for sp in timeline.camera_spans(cid, s0, s1)
                if sp.timeline_end > sp.timeline_start + _WINDOW_EPS
            ]
            if not kept:
                expanded.append((cam_ids, fb_sid, (None,), s0, s1))
                continue
            for sp in kept:
                expanded.append((cam_ids, fb_sid, (sp,), sp.timeline_start, sp.timeline_end))
            continue

        per_cam_spans: dict[str, list[CameraSpan | HoleSpan]] = {}
        splits = {s0, s1}
        for cid in cam_ids:
            if cid not in known_cams:
                per_cam_spans[cid] = []
                continue
            kept = [
                sp
                for sp in timeline.camera_spans(cid, s0, s1)
                if sp.timeline_end > sp.timeline_start + _WINDOW_EPS
            ]
            per_cam_spans[cid] = kept
            for sp in kept:
                if s0 + _WINDOW_EPS < sp.timeline_start < s1 - _WINDOW_EPS:
                    splits.add(sp.timeline_start)
                if s0 + _WINDOW_EPS < sp.timeline_end < s1 - _WINDOW_EPS:
                    splits.add(sp.timeline_end)
        ordered_splits = sorted(splits)
        for sub0, sub1 in itertools.pairwise(ordered_splits):
            if sub1 <= sub0 + _WINDOW_EPS:
                continue
            mid = 0.5 * (sub0 + sub1)
            tile_spans: tuple[_SpanOrHole, ...] = tuple(
                next(
                    (
                        sp
                        for sp in per_cam_spans[cid]
                        if sp.timeline_start <= mid <= sp.timeline_end
                    ),
                    None,
                )
                for cid in cam_ids
            )
            expanded.append((cam_ids, fb_sid, tile_spans, sub0, sub1))
    return expanded


def _tile_continuous(prev: CompositeTileSlice, cur: CompositeTileSlice, prev_dur: float) -> bool:
    if prev.camera_id != cur.camera_id or prev.source_mode != cur.source_mode:
        return False
    if prev.source_mode == "slate":
        return True
    if prev.src_file != cur.src_file or prev.source_id != cur.source_id:
        return False
    if prev.crop != cur.crop:
        return False
    if prev.source_start_sec is None and cur.source_start_sec is None:
        return True
    if prev.source_start_sec is None or cur.source_start_sec is None:
        return False
    if prev.source_mode == "hold":
        return abs(prev.source_start_sec - cur.source_start_sec) <= _PTS_CONT_TOL_SEC
    return abs((prev.source_start_sec + prev_dur) - cur.source_start_sec) <= _PTS_CONT_TOL_SEC


def _slices_continuous(prev: ResolvedSlice, cur: ResolvedSlice) -> bool:
    if len(prev.tiles) != len(cur.tiles):
        return False
    if prev.tiles:
        return all(
            _tile_continuous(pt, ct, prev.chunk.duration_sec)
            for pt, ct in zip(prev.tiles, cur.tiles, strict=True)
        )
    if prev.source_mode != cur.source_mode:
        return False
    if prev.source_mode == "slate":
        return True
    if prev.src_file != cur.src_file or prev.source_id != cur.source_id:
        return False
    if prev.crop != cur.crop:
        return False
    if prev.source_start_sec is None and cur.source_start_sec is None:
        return True
    if prev.source_start_sec is None or cur.source_start_sec is None:
        return False
    if prev.source_mode == "hold":
        return abs(prev.source_start_sec - cur.source_start_sec) <= _PTS_CONT_TOL_SEC
    expected_next = prev.source_start_sec + prev.chunk.duration_sec
    return abs(expected_next - cur.source_start_sec) <= _PTS_CONT_TOL_SEC


def _resolve_composite_tile(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    cid: str,
    sp: _SpanOrHole,
    q_s0: float,
    *,
    rect: CompositeTileRect | None = None,
    shot_framing: Shot | None = None,
    aspect: str = "16:9",
) -> CompositeTileSlice:
    cam = next((c for c in project.timeline.cameras if c.id == cid), None)
    if cam is None:
        return CompositeTileSlice(cid, None, "", None, "slate", None)
    has_usable_sync = any(row.usable for m in cam.media for row in m.sync)
    if sp is None and (has_usable_sync or not (cam.media and cam.media[0].source_id in sources)):
        return CompositeTileSlice(cid, None, "", None, "slate", None)
    if isinstance(sp, CameraSpan):
        media = next((m for m in cam.media if m.id == sp.media_id), None)
        if media is None or media.source_id not in sources:
            return CompositeTileSlice(cid, None, "", None, "slate", None)
    t_path, t_sid, t_pts, t_mode = _slice_pts_from_span(project, sources, cid, None, (sp, q_s0))
    if t_mode == "slate":
        return CompositeTileSlice(cid, None, t_sid, None, "slate", None)
    dims = _camera_source_dims(project, t_sid)
    crop: PixelCrop | None = None
    if rect is not None and dims is not None:
        box = resolve_frame_box(
            shot_framing.framing if shot_framing is not None else None,
            aspect,
            cam.framing_default,
        )
        if box is not None:
            crop = compute_tile_cover_crop(dims, rect, cx=box.cx, cy=box.cy, zoom=box.zoom)
    return CompositeTileSlice(
        camera_id=cid,
        src_file=t_path,
        source_id=t_sid,
        source_start_sec=t_pts,
        source_mode=t_mode,
        source_dims=dims,
        crop=crop,
    )


def _single_slice_crop(
    project: EpisodeProject,
    cam_id: str,
    source_id: str,
    window: tuple[float, float],
    target: tuple[int, int, str],
) -> PixelCrop | None:
    dims = _camera_source_dims(project, source_id)
    if dims is None:
        return None
    cw, ch, aspect = target
    rect = CompositeTileRect(0, 0, cw, ch)
    cam = next((c for c in project.timeline.cameras if c.id == cam_id), None)
    shot = _active_shot(project, cam_id, window[0], window[1])
    box = resolve_frame_box(
        shot.framing if shot is not None else None,
        aspect,
        cam.framing_default if cam is not None else None,
    )
    if box is None:
        return compute_tile_cover_crop(dims, rect)
    return compute_tile_cover_crop(dims, rect, cx=box.cx, cy=box.cy, zoom=box.zoom)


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
    *,
    canvas: tuple[int, int, str] | None = None,
) -> tuple[ResolvedSlice, ...]:
    expanded = _expand_camera_spans(project, timeline, windows)
    base_start, base_frames, fps, chunk_hash = base_spec
    origin_f = round(base_start * fps.fps)
    slices: list[ResolvedSlice] = []
    consumed_f = 0
    last_idx = len(expanded) - 1
    cw_raw, ch_raw, aspect = canvas if canvas is not None else (1920, 1080, "16:9")
    cw, ch = max(4, cw_raw - (cw_raw % 2)), max(4, ch_raw - (ch_raw % 2))
    for idx, (cam_ids, fb_sid, spans, sub_s0, s1) in enumerate(expanded):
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
        chunk = _vp.ExportChunk(
            index=len(slices),
            start_frame=origin_f + consumed_f,
            end_frame=origin_f + rel_end_f,
            frame_count=nf,
            start_sec=q_s0,
            end_sec=q_s0 + q_dur,
            duration_sec=q_dur,
            chunk_hash=chunk_hash,
        )
        consumed_f = rel_end_f
        if len(cam_ids) == 1:
            path, sid, pts, mode = _slice_pts_from_span(
                project, sources, cam_ids[0], fb_sid, (spans[0], q_s0)
            )
            crop = (
                None
                if mode == "slate"
                else _single_slice_crop(project, cam_ids[0], sid, (sub_s0, s1), (cw, ch, aspect))
            )
            slices.append(
                ResolvedSlice(
                    chunk=chunk,
                    src_file=path,
                    source_id=sid,
                    source_start_sec=pts,
                    source_mode=mode,
                    crop=crop,
                )
            )
            continue
        rects = compute_composite_tile_rects(len(cam_ids), cw, ch)
        lead_shot = _active_shot(project, cam_ids[0], sub_s0, s1)
        tile_slices = tuple(
            _resolve_composite_tile(
                project,
                sources,
                cid,
                sp,
                q_s0,
                rect=rect,
                shot_framing=lead_shot if t_idx == 0 else None,
                aspect=aspect,
            )
            for t_idx, (cid, sp, rect) in enumerate(zip(cam_ids, spans, rects, strict=True))
        )
        lead_file = tile_slices[0].src_file or next(iter(sources.values()), Path("slate"))
        slices.append(
            ResolvedSlice(
                chunk=chunk,
                src_file=lead_file,
                source_id=tile_slices[0].source_id,
                source_start_sec=tile_slices[0].source_start_sec,
                source_mode=tile_slices[0].source_mode,
                tiles=tile_slices,
            )
        )
    return _coalesce_slices(slices)


def _spec_overlaps_entry(
    project: EpisodeProject,
    timeline: SessionTimeline,
    spec: _vo.ExportChunkSpec,
    entry: _vo.IncrementalChunkEntry,
) -> bool:
    for sp in spec.shot_spans:
        if sp.crop_key.endswith("|gap"):
            tl_a = spec.start_sec + sp.source_start_sec
            tl_b = spec.start_sec + sp.source_end_sec
            if tl_b > entry.start_sec + _WINDOW_EPS and tl_a < entry.end_sec - _WINDOW_EPS:
                return True
            continue
        track_id = camera_lead_track_id(project, sp.camera_id)
        if track_id and timeline.lane_clip_spans(track_id):
            mapped = timeline.map_source_spans(
                track_id, [(SourceSec(sp.source_start_sec), SourceSec(sp.source_end_sec))]
            )
            for tl_a, tl_b in mapped[0]:
                if (
                    float(tl_b) > entry.start_sec + _WINDOW_EPS
                    and float(tl_a) < entry.end_sec - _WINDOW_EPS
                ):
                    return True
        elif (
            sp.source_end_sec > entry.start_sec + _WINDOW_EPS
            and sp.source_start_sec < entry.end_sec - _WINDOW_EPS
        ):
            return True
    return False


def resolve_chunk_shot_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    spec: _vo.ExportChunkSpec,
    entry: _vo.IncrementalChunkEntry,
    *,
    canvas: tuple[int, int, str] | None = None,
) -> tuple[ResolvedSlice, ...]:
    """Fill gaps, expand intra-shot ``camera_spans``, quantize to CFR, and resolve slices."""
    cams = project.timeline.cameras
    fb_cam = (cams[0].id, None) if cams else (spec.shot_spans[0].camera_id, None)
    if project.timeline.program.shots and _spec_overlaps_entry(project, timeline, spec, entry):
        ordered = [
            (sh.cam, None if cams else spec.shot_spans[0].source_id, sh.start, sh.end)
            for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id))
        ]
    else:
        ordered = []
    windows = _fill_shot_gaps(ordered, entry.start_sec, entry.end_sec, fb_cam)
    preset = _vp.VIDEO_EXPORT_PRESETS.get(spec.preset_id)
    eff_canvas = canvas or (
        spec.width,
        spec.height,
        preset.aspect if preset is not None else "16:9",
    )
    return _build_resolved_slices(
        project,
        sources,
        timeline,
        windows,
        (entry.start_sec, entry.frame_count, spec.fps, entry.chunk_hash),
        canvas=eff_canvas,
    )


def resolve_social_shot_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    clip_plan: SocialVideoClipPlanResult,
    fps: _vp.FrameRate,
    *,
    canvas: tuple[int, int, str] | None = None,
) -> tuple[ResolvedSlice, ...]:
    """Partition `[clip_plan.start_sec, clip_plan.end_sec]` across shots and ``camera_spans``."""
    cams = project.timeline.cameras
    fb_cam = (cams[0].id if cams else "", None)
    ordered = [
        (sh.cam, None, sh.start, sh.end)
        for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id))
    ]
    windows = _fill_shot_gaps(ordered, clip_plan.start_sec, clip_plan.end_sec, fb_cam)
    total_nf = max(1, round(Fraction(str(clip_plan.duration_sec)) * fps.fraction))
    chunk_hash = str(clip_plan.plan.sidecar.get("subplan_hash", "0" * 64))
    preset = _vp.VIDEO_EXPORT_PRESETS.get(clip_plan.preset_id)
    eff_canvas = canvas or (
        (preset.width, preset.height, preset.aspect) if preset is not None else (1080, 1920, "9:16")
    )
    return _build_resolved_slices(
        project,
        sources,
        timeline,
        windows,
        (clip_plan.start_sec, total_nf, fps, chunk_hash),
        canvas=eff_canvas,
    )


def _slice_rel_span_token(sl: ResolvedSlice, piece_start: float) -> str:
    rel_s = round(sl.chunk.start_sec - piece_start, 6)
    rel_e = round(sl.chunk.end_sec - piece_start, 6)
    return f"{rel_s:.6f}-{rel_e:.6f}"


def chunk_sync_cache_key(base_hash: str, slices: Sequence[ResolvedSlice]) -> str:
    """Fold resolved camera source ids, sync PTS offsets, and piece-relative durations."""
    piece_start = min((sl.chunk.start_sec for sl in slices), default=0.0)
    if not any(sl.tiles for sl in slices):
        parts = "|".join(
            f"{sl.source_mode}:{sl.source_id}:"
            f"{'' if sl.source_start_sec is None else f'{round(sl.source_start_sec, 6):.6f}'}"
            f"{'' if sl.crop is None else f'#{sl.crop.ffmpeg_filter()}'}"
            f"@{_slice_rel_span_token(sl, piece_start)}"
            for sl in slices
        )
        return hashlib.sha256(f"{base_hash}\0{parts}".encode()).hexdigest()

    tokens: list[str] = [base_hash]
    for sl in slices:
        tokens.append(_slice_rel_span_token(sl, piece_start))
        if not sl.tiles:
            pts_tok = "" if sl.source_start_sec is None else f"{round(sl.source_start_sec, 6):.6f}"
            tokens.extend(("single", sl.source_mode, sl.source_id, pts_tok))
            if sl.crop is not None:
                tokens.append(sl.crop.ffmpeg_filter())
            continue
        tokens.append(f"composite:{len(sl.tiles)}")
        for tile in sl.tiles:
            t_pts = (
                "" if tile.source_start_sec is None else f"{round(tile.source_start_sec, 6):.6f}"
            )
            dims_tok = (
                "" if tile.source_dims is None else f"{tile.source_dims[0]}x{tile.source_dims[1]}"
            )
            crop_tok = "" if tile.crop is None else tile.crop.ffmpeg_filter()
            tokens.extend(
                (
                    tile.camera_id,
                    tile.source_mode,
                    tile.source_id,
                    "" if tile.src_file is None else str(tile.src_file),
                    t_pts,
                    dims_tok,
                    crop_tok,
                )
            )
    return hashlib.sha256("\0".join(tokens).encode("utf-8")).hexdigest()
