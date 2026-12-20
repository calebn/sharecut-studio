"""Project media overlay (b-roll and still) resolution & cache fingerprinting (VID-11)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg.video_args import ChunkOverlayInput
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_render_sources import ResolvedSlice
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.coded_error import CodedValueError

_OVERLAY_EPS = 1e-9
_MEDIA_OVERLAY_KINDS = frozenset({"broll", "still"})


@dataclass(frozen=True)
class ResolvedRenderOverlay:
    """Validated project media overlay bound to contained file path, rect, and file stat."""

    overlay_input: ChunkOverlayInput
    media_size: int
    media_mtime_ns: int
    framing_sig: str


def _resolve_one_overlay(
    ws: ProjectWorkspace,
    ws_root: Path,
    ov: object,
    *,
    preset: _vp.VideoExportPreset,
    availability: _vp.PresetAvailability,
    span: tuple[float, float],
) -> ResolvedRenderOverlay:
    from podcast_mcp.models.video import Overlay

    assert isinstance(ov, Overlay)
    s0, s1 = span
    src = ws.project.source_by_id(ov.ref)
    if src is None:
        raise CodedValueError(
            f"Overlay {ov.id!r} media source {ov.ref!r} is missing.",
            code="missing_media",
        )
    media_path = _resolve_contained_path(ws_root, src.path, label=f"overlay {ov.id}")
    if not media_path.is_file():
        raise CodedValueError(
            f"Overlay {ov.id!r} media file is absent on disk.",
            code="missing_media",
        )
    stat_res = media_path.stat()
    src_w, src_h = (src.video.width, src.video.height) if src.video is not None else (None, None)
    rect = _vo.resolve_overlay_rect(
        ov.kind,
        aspect=preset.aspect,
        canvas_width=availability.effective_width,
        canvas_height=availability.effective_height,
        fit_mode="cover",
        source_width=src_w,
        source_height=src_h,
    )
    source_start_sec = max(0.0, s0 - ov.start) if ov.kind == "broll" else 0.0
    eng_ov = _vo.VideoOverlay(
        overlay_id=ov.id,
        kind=ov.kind,
        row=ov.z,
        start_sec=s0,
        end_sec=s1,
        content=_vo.MediaOverlayContent(
            asset_id=ov.ref,
            source_start_sec=source_start_sec,
            fit_mode="cover",
        ),
    )
    frame_box = (
        ov.framing.get(preset.aspect)
        if ov.framing and preset.aspect in ("16:9", "9:16", "1:1")
        else None
    )
    framing_sig = (
        ""
        if frame_box is None
        else f"{frame_box.aspect}:{frame_box.cx:.6f}:{frame_box.cy:.6f}:{frame_box.zoom:.6f}"
    )
    return ResolvedRenderOverlay(
        overlay_input=ChunkOverlayInput(overlay=eng_ov, media_path=media_path, rect=rect),
        media_size=stat_res.st_size,
        media_mtime_ns=stat_res.st_mtime_ns,
        framing_sig=framing_sig,
    )


def resolve_project_render_overlays(
    ws: ProjectWorkspace,
    ws_root: Path,
    *,
    preset: _vp.VideoExportPreset,
    availability: _vp.PresetAvailability,
    window: tuple[float, float] | None = None,
) -> tuple[ResolvedRenderOverlay, ...]:
    """Resolve and validate active ``broll`` and ``still`` overlays for a render target."""
    win_start, win_end = window if window is not None else (None, None)
    raw_overlays = sorted(
        ws.project.timeline.program.overlays,
        key=lambda o: (o.z, o.start, o.end, o.id),
    )
    resolved: list[ResolvedRenderOverlay] = []
    for ov in raw_overlays:
        if ov.kind not in _MEDIA_OVERLAY_KINDS:
            continue
        s0 = ov.start if win_start is None else max(win_start, ov.start)
        s1 = ov.end if win_end is None else min(win_end, ov.end)
        if s1 <= s0 + _OVERLAY_EPS:
            continue
        resolved.append(
            _resolve_one_overlay(
                ws, ws_root, ov, preset=preset, availability=availability, span=(s0, s1)
            )
        )
    return tuple(resolved)


def overlays_for_range(
    overlays: Sequence[ResolvedRenderOverlay],
    start_sec: float,
    end_sec: float,
) -> tuple[ResolvedRenderOverlay, ...]:
    """Filter *overlays* overlapping ``[start_sec, end_sec]`` in deterministic z-order."""
    matched = [
        item
        for item in overlays
        if item.overlay_input.overlay.start_sec < end_sec - _OVERLAY_EPS
        and item.overlay_input.overlay.end_sec > start_sec + _OVERLAY_EPS
    ]
    matched.sort(
        key=lambda item: (
            item.overlay_input.overlay.row,
            item.overlay_input.overlay.start_sec,
            item.overlay_input.overlay.overlay_id,
        )
    )
    return tuple(matched)


def chunk_overlay_inputs(
    overlays: Sequence[ResolvedRenderOverlay],
    chunk: _vp.ExportChunk,
) -> tuple[ChunkOverlayInput, ...]:
    """Return engine ``ChunkOverlayInput`` items overlapping *chunk*."""
    return tuple(
        item.overlay_input for item in overlays_for_range(overlays, chunk.start_sec, chunk.end_sec)
    )


def overlays_for_slices(
    overlays: Sequence[ResolvedRenderOverlay],
    slices: Sequence[ResolvedSlice],
) -> tuple[ResolvedRenderOverlay, ...]:
    """Return resolved overlays overlapping any slice in *slices*."""
    if not overlays or not slices:
        return ()
    win_start = min(sl.chunk.start_sec for sl in slices)
    win_end = max(sl.chunk.end_sec for sl in slices)
    return overlays_for_range(overlays, win_start, win_end)


def chunk_overlay_cache_key(
    base_key: str,
    active_overlays: Sequence[ResolvedRenderOverlay],
) -> str:
    """Fold active overlays, geometry, and media stat fingerprints into chunk cache key."""
    if not active_overlays:
        return base_key
    parts: list[str] = []
    for item in active_overlays:
        ov = item.overlay_input.overlay
        content = ov.content
        src_start = (
            content.source_start_sec if isinstance(content, _vo.MediaOverlayContent) else 0.0
        )
        rect = item.overlay_input.rect
        parts.append(
            ":".join(
                (
                    ov.overlay_id,
                    ov.kind,
                    str(ov.row),
                    f"{ov.start_sec:.6f}",
                    f"{ov.end_sec:.6f}",
                    f"{src_start:.6f}",
                    f"{rect.x},{rect.y},{rect.width},{rect.height}",
                    str(item.media_size),
                    str(item.media_mtime_ns),
                    item.framing_sig,
                )
            )
        )
    return hashlib.sha256(f"{base_key}\0{'|'.join(parts)}".encode()).hexdigest()


__all__ = [
    "ResolvedRenderOverlay",
    "chunk_overlay_cache_key",
    "chunk_overlay_inputs",
    "overlays_for_range",
    "overlays_for_slices",
    "resolve_project_render_overlays",
]
