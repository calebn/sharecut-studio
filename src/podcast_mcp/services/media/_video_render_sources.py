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
from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.ffmpeg.video_args import ChunkSourceMode
from podcast_mcp.engines.ffmpeg.video_composite_args import (
    CompositeTileRect,
    TileSourceMode,
    compute_composite_tile_rects,
    compute_tile_cover_crop,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_colors import SourceColors, source_colors
from podcast_mcp.engines.video_reframe import PixelCrop, WholePicture
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Aspect, Camera, FrameBox
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_shown_camera import (
    WINDOW_EPS,
    Window,
    active_shot,
    fill_shot_gaps,
    find_camera_files,
    picture_windows,
    shot_framing,
)
from podcast_mcp.services.media.video_export import (
    _episode_duration_sec,
    resolve_frame_box,
)
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.engines import video_export_orchestrator as _vo
    from podcast_mcp.services.media.video_export import SocialVideoClipPlanResult

_CACHE_DIR_RE = re.compile(
    r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})*\Z"
)
_PTS_CONT_TOL_SEC = 1e-3


@dataclass(frozen=True)
class _Stretch:
    """Part of a window on one frame of each file; without *spans* no camera has a picture."""

    window: Window
    spans: tuple[CameraSpan, ...]
    start: float
    end: float


@dataclass(frozen=True)
class CompositeTileSlice:
    """One camera tile resolved inside a composite (2-up to 9-up) slice."""

    camera_id: str
    src_file: Path
    source_id: str
    source_start_sec: float
    source_mode: TileSourceMode = "play"
    source_dims: tuple[int, int] | None = None
    crop: PixelCrop | WholePicture | None = None
    colors: SourceColors | None = None


@dataclass(frozen=True)
class ResolvedSlice:
    """One contiguous camera sub-span resolved to its media file and source PTS."""

    chunk: _vp.ExportChunk
    src_file: Path
    source_id: str
    source_start_sec: float | None
    source_mode: ChunkSourceMode = "play"
    tiles: tuple[CompositeTileSlice, ...] = ()
    crop: PixelCrop | WholePicture | None = None
    colors: SourceColors | None = None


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


def resolve_camera_sources(
    ws: ProjectWorkspace,
    ws_root: Path,
    window: tuple[float, float] | None = None,
    *,
    to_fetch: bool = False,
) -> Mapping[str, Path]:
    """The camera files by ``source_id``. Refuses when one that the show or *window* shows is gone.

    One that is only in the bucket counts as gone, unless it is still *to_fetch*.
    """
    start, end = window or (0.0, _episode_duration_sec(ws.project))
    files = find_camera_files(ws.project, ws_root, start, end)
    if files.refusal is not None:
        raise CodedValueError(files.refusal, code="missing_media")
    if files.not_fetched is not None and not to_fetch:
        raise CodedValueError(files.not_fetched, code="source_released")
    return files.found


def _fallback_camera_source(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    camera_id: str,
    fallback_source_id: str | None = None,
) -> tuple[Path, str]:
    cam = _camera(project, camera_id)
    if cam is not None:
        if fallback_source_id is not None and fallback_source_id in sources:
            return sources[fallback_source_id], fallback_source_id
        if cam.media and cam.media[0].source_id in sources:
            sid = cam.media[0].source_id
            return sources[sid], sid
    if fallback_source_id is not None and fallback_source_id in sources:
        return sources[fallback_source_id], fallback_source_id
    first = next(iter(sources.items()), None)
    if first is None:
        raise CodedValueError(
            "No camera media sources are available for video render.",
            code="missing_media",
        )
    first_sid, first_path = first
    return first_path, first_sid


def _camera(project: EpisodeProject, camera_id: str) -> Camera | None:
    return next((c for c in project.timeline.cameras if c.id == camera_id), None)


def _frame_in_file(
    project: EpisodeProject, sources: Mapping[str, Path], span: CameraSpan, at_sec: float
) -> tuple[Path, str, float, TileSourceMode]:
    """The file, its source id, its second at *at_sec* in the show, and whether it stands still."""
    cam = _camera(project, span.camera_id)
    source_id = next((m.source_id for m in cam.media if m.id == span.media_id), "") if cam else ""
    if source_id not in sources:
        raise CodedValueError(f"No file for camera {span.camera_id!r}.", code="missing_media")
    source = project.source_by_id(source_id)
    base_pts = source.video.start_pts_sec if source is not None and source.video else 0.0
    sample_t = min(span.timeline_end, max(at_sec, span.timeline_start))
    return (
        sources[source_id],
        source_id,
        max(0.0, float(span.pts_at(sample_t)) - base_pts),
        "hold" if span.how == "hold" else "play",
    )


def _camera_source_dims(project: EpisodeProject, source_id: str) -> tuple[int, int] | None:
    src_obj = project.source_by_id(source_id)
    if src_obj is None or src_obj.video is None:
        return None
    return src_obj.video.shown_size


def _squared(project: EpisodeProject, source_id: str) -> tuple[int, int] | None:
    src_obj = project.source_by_id(source_id)
    return src_obj.video.square_pixel_size if src_obj and src_obj.video else None


def _camera_fit(
    project: EpisodeProject,
    source_id: str,
    dims: tuple[int, int],
    rect: CompositeTileRect,
    box: FrameBox | None,
) -> PixelCrop | WholePicture | None:
    if box is not None and box.whole:
        return WholePicture(squared=_squared(project, source_id))
    cx, cy, zoom = (0.5, 0.5, 1.0) if box is None else (box.cx, box.cy, box.zoom)
    crop = compute_tile_cover_crop(dims, rect, cx=cx, cy=cy, zoom=zoom)
    return None if crop is None else replace(crop, squared=_squared(project, source_id))


def _colors(project: EpisodeProject, source_id: str) -> SourceColors:
    src_obj = project.source_by_id(source_id)
    return source_colors(src_obj.video if src_obj is not None else None)


def _table_name(item: ResolvedSlice | CompositeTileSlice) -> str:
    table = item.colors.table if item.colors is not None else None
    return "" if table is None else table.name


def _stretches(
    project: EpisodeProject, timeline: SessionTimeline, windows: Sequence[Window]
) -> list[_Stretch]:
    """*windows* cut wherever a camera in them goes on in another file, or stands still."""
    known = {camera.id for camera in project.timeline.cameras}
    out: list[_Stretch] = []
    for window in windows:
        cam_ids, _sid, start, end = window
        spans = [
            sp
            for cam_id in cam_ids
            if cam_id in known
            for sp in timeline.camera_spans(cam_id, start, end)
            if isinstance(sp, CameraSpan) and sp.timeline_end > sp.timeline_start + WINDOW_EPS
        ]
        inside = (at for sp in spans for at in (sp.timeline_start, sp.timeline_end))
        cuts = {at for at in inside if start + WINDOW_EPS < at < end - WINDOW_EPS}
        for lo, hi in itertools.pairwise(sorted({start, end, *cuts})):
            mid = (lo + hi) / 2.0
            shown = tuple(sp for sp in spans if sp.timeline_start <= mid < sp.timeline_end)
            if hi > lo + WINDOW_EPS:
                out.append(_Stretch(window, shown, lo, hi))
    return out


def _tile_continuous(prev: CompositeTileSlice, cur: CompositeTileSlice, prev_dur: float) -> bool:
    if prev.camera_id != cur.camera_id or prev.source_mode != cur.source_mode:
        return False
    if prev.src_file != cur.src_file or prev.source_id != cur.source_id:
        return False
    if prev.crop != cur.crop:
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
    span: CameraSpan,
    at_sec: float,
    *,
    rect: CompositeTileRect,
    framing: Mapping[Aspect, FrameBox] | None,
    aspect: str,
) -> CompositeTileSlice:
    path, source_id, pts, mode = _frame_in_file(project, sources, span, at_sec)
    dims = _camera_source_dims(project, source_id)
    crop: PixelCrop | WholePicture | None = None
    if dims is not None:
        box = resolve_frame_box(framing, aspect, _camera(project, span.camera_id))
        if box is not None or _squared(project, source_id) is not None:
            crop = _camera_fit(project, source_id, dims, rect, box)
    return CompositeTileSlice(
        camera_id=span.camera_id,
        src_file=path,
        source_id=source_id,
        source_start_sec=pts,
        source_mode=mode,
        source_dims=dims,
        crop=crop,
        colors=_colors(project, source_id),
    )


def _single_slice_crop(
    project: EpisodeProject,
    cam_id: str,
    source_id: str,
    framing: Mapping[Aspect, FrameBox] | None,
    target: tuple[int, int, str],
) -> PixelCrop | WholePicture | None:
    dims = _camera_source_dims(project, source_id)
    if dims is None:
        return None
    cw, ch, aspect = target
    rect = CompositeTileRect(0, 0, cw, ch)
    box = resolve_frame_box(framing, aspect, _camera(project, cam_id))
    return _camera_fit(project, source_id, dims, rect, box)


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
    windows: Sequence[Window],
    base_spec: tuple[float, int, _vp.FrameRate, str],
    *,
    canvas: tuple[int, int, str] | None = None,
) -> tuple[ResolvedSlice, ...]:
    stretches = _stretches(project, timeline, windows)
    base_start, base_frames, fps, chunk_hash = base_spec
    origin_f = round(base_start * fps.fps)
    slices: list[ResolvedSlice] = []
    consumed_f = 0
    last_idx = len(stretches) - 1
    cw_raw, ch_raw, aspect = canvas if canvas is not None else (1920, 1080, "16:9")
    cw, ch = max(4, cw_raw - (cw_raw % 2)), max(4, ch_raw - (ch_raw % 2))
    for idx, stretch in enumerate(stretches):
        spans, sub_s0, s1 = stretch.spans, stretch.start, stretch.end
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
        if not spans:
            # Nothing says where a file belongs without a sync, so playing it would be a guess.
            (cam_id, *_), fallback, _, _ = stretch.window
            path, sid = _fallback_camera_source(project, sources, cam_id, fallback)
            slices.append(ResolvedSlice(chunk, path, sid, None, "slate"))
            continue
        shot = active_shot(project, sub_s0, s1)
        if len(spans) == 1:
            lead = spans[0].camera_id
            path, sid, pts, mode = _frame_in_file(project, sources, spans[0], q_s0)
            slices.append(
                ResolvedSlice(
                    chunk=chunk,
                    src_file=path,
                    source_id=sid,
                    source_start_sec=pts,
                    source_mode=mode,
                    crop=_single_slice_crop(
                        project, lead, sid, shot_framing(shot, lead), (cw, ch, aspect)
                    ),
                    colors=_colors(project, sid),
                )
            )
            continue
        rects = compute_composite_tile_rects(len(spans), cw, ch)
        tile_slices = tuple(
            _resolve_composite_tile(
                project,
                sources,
                span,
                q_s0,
                rect=rect,
                framing=shot_framing(shot, span.camera_id),
                aspect=aspect,
            )
            for span, rect in zip(spans, rects, strict=True)
        )
        slices.append(
            ResolvedSlice(
                chunk=chunk,
                src_file=tile_slices[0].src_file,
                source_id=tile_slices[0].source_id,
                source_start_sec=tile_slices[0].source_start_sec,
                source_mode=tile_slices[0].source_mode,
                tiles=tile_slices,
            )
        )
    return _coalesce_slices(slices)


def resolve_chunk_shot_slices(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    spec: _vo.ExportChunkSpec,
    entry: _vo.IncrementalChunkEntry,
    *,
    canvas: tuple[int, int, str] | None = None,
) -> tuple[ResolvedSlice, ...]:
    """What the edit shows during *entry*, cut into slices of whole frames."""
    cams = project.timeline.cameras
    fb_cam = (cams[0].id, None) if cams else (spec.shot_spans[0].camera_id, None)
    ordered = [
        (sh.cam, None if cams else spec.shot_spans[0].source_id, sh.start, sh.end)
        for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id))
    ]
    planned = fill_shot_gaps(ordered, entry.start_sec, entry.end_sec, fb_cam)
    windows = picture_windows(timeline, planned, entry.start_sec, entry.end_sec)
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
    planned = fill_shot_gaps(ordered, clip_plan.start_sec, clip_plan.end_sec, fb_cam)
    windows = picture_windows(timeline, planned, clip_plan.start_sec, clip_plan.end_sec)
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
            f"{_table_name(sl)}"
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
            tokens.append(_table_name(sl))
            continue
        tokens.append(f"composite:{len(sl.tiles)}")
        for tile in sl.tiles:
            dims_tok = (
                "" if tile.source_dims is None else f"{tile.source_dims[0]}x{tile.source_dims[1]}"
            )
            crop_tok = "" if tile.crop is None else tile.crop.ffmpeg_filter()
            tokens.extend(
                (
                    tile.camera_id,
                    tile.source_mode,
                    tile.source_id,
                    str(tile.src_file),
                    f"{round(tile.source_start_sec, 6):.6f}",
                    dims_tok,
                    crop_tok,
                    _table_name(tile),
                )
            )
    return hashlib.sha256("\0".join(tokens).encode("utf-8")).hexdigest()


def chunk_file_cache_key(
    base_key: str, project: EpisodeProject, slices: Sequence[ResolvedSlice]
) -> str:
    shown = {sl.source_id for sl in slices}
    shown.update(tile.source_id for sl in slices for tile in sl.tiles)
    files = "\0".join(
        f"{source.id}:{source.storage.quick_fp}"
        for source_id in sorted(shown)
        if (source := project.source_by_id(source_id)) and source.storage
    )
    return hashlib.sha256(f"{base_key}\0{files}".encode()).hexdigest()
