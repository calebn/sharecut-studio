"""Project media overlay (b-roll and still) resolution & cache fingerprinting (VID-11)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg.video_args import ChunkOverlayInput
from podcast_mcp.engines.video_colors import source_colors
from podcast_mcp.engines.video_reframe import OverlayCrop, WholePicture
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import FrameBox, Overlay, VideoStreamInfo, crop_for
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._see_through import picture_is_see_through
from podcast_mcp.services.media._video_render_sources import ResolvedSlice
from podcast_mcp.services.media.storage_restore import empty_claim
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_head_tail
from podcast_mcp.util.project_state import file_revision_key

_OVERLAY_EPS = 1e-9
#: Changes with which frames an overlay covers and shows, so older pieces are drawn again.
_COVER_REV = 3
_MEDIA_OVERLAY_KINDS = frozenset({"broll", "still"})

#: Width, height and aspect of the frame to draw into.
Canvas = tuple[int, int, _vp.AspectRatio]


@dataclass(frozen=True)
class ResolvedRenderOverlay:
    """Validated project media overlay bound to contained file path, rect, crop & fingerprint."""

    overlay_input: ChunkOverlayInput
    media_fingerprint: str


def _overlay_fit(
    media_path: Path,
    kind: str,
    video: VideoStreamInfo | None,
    aspect: _vp.AspectRatio,
    box: FrameBox | None,
) -> OverlayCrop | WholePicture:
    squared = video.square_pixel_size if video else None
    if box is None:
        return OverlayCrop(aspect, squared=squared)
    if box.whole:
        return WholePicture(kind == "still" and picture_is_see_through(media_path), squared)
    return OverlayCrop(aspect, box.cx, box.cy, box.zoom, squared)


def resolve_overlay_media(
    project: EpisodeProject, ws_root: Path, ov: Overlay, canvas: Canvas, span: tuple[float, float]
) -> ResolvedRenderOverlay:
    """The file, place and crop of the ``broll`` or ``still`` *ov* on *canvas* for *span*."""
    width, height, aspect = canvas
    s0, s1 = span
    src = project.source_by_id(ov.ref)
    if src is None:
        raise CodedValueError(
            f"Overlay {ov.id!r} media source {ov.ref!r} is missing.",
            code="missing_media",
        )
    media_path = _resolve_contained_path(ws_root, src.path, label=f"overlay {ov.id}")
    remote = None if src.storage is None else src.storage.remote
    freed = remote is not None and remote.released
    if not media_path.is_file() or (freed and empty_claim(media_path)):
        if freed:
            raise CodedValueError(
                f"The original of {src.label or media_path.name} is only in your bucket. "
                "Get originals back in Storage.",
                code="source_released",
            )
        raise CodedValueError(
            f"Overlay {ov.id!r} media file is absent on disk.",
            code="missing_media",
        )
    rect = _vo.resolve_overlay_rect(
        ov.kind, aspect=aspect, canvas_width=width, canvas_height=height, fit_mode="cover"
    )
    crop = _overlay_fit(media_path, ov.kind, src.video, aspect, crop_for(ov.framing, aspect))
    source_start_sec = ov.source_start + max(0.0, s0 - ov.start) if ov.kind == "broll" else 0.0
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
    colors = source_colors(src.video) if ov.kind == "broll" else None
    fingerprint = f"{file_revision_key(media_path)}:{sha256_head_tail(media_path)}"
    if colors is not None and colors.table is not None:
        fingerprint += f":{colors.table.name}"
    return ResolvedRenderOverlay(
        overlay_input=ChunkOverlayInput(
            overlay=eng_ov,
            media_path=media_path,
            rect=rect,
            crop=crop,
            media_length_sec=src.duration_sec if ov.kind == "broll" else None,
            colors=colors,
        ),
        media_fingerprint=fingerprint,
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
    canvas = (availability.effective_width, availability.effective_height, preset.aspect)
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
        resolved.append(resolve_overlay_media(ws.project, ws_root, ov, canvas, (s0, s1)))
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
    *,
    piece_start_sec: float = 0.0,
) -> str:
    """Fold active overlays, geometry, crop & content fingerprints relative to *piece_start_sec*."""
    if not active_overlays:
        return base_key
    tokens: list[str] = [base_key]
    for item in active_overlays:
        ov = item.overlay_input.overlay
        content = ov.content
        src_start = (
            content.source_start_sec if isinstance(content, _vo.MediaOverlayContent) else 0.0
        )
        rect = item.overlay_input.rect
        crop = item.overlay_input.crop
        rel_s = round(ov.start_sec - piece_start_sec, 6)
        rel_e = round(ov.end_sec - piece_start_sec, 6)
        tokens.extend(
            (
                ov.overlay_id,
                f"{ov.kind}-{_COVER_REV}",
                str(ov.row),
                f"{rel_s:.6f}",
                f"{rel_e:.6f}",
                f"{src_start:.6f}",
                f"{rect.x},{rect.y},{rect.width},{rect.height}",
                crop.ffmpeg_filter() if crop is not None else "",
                str(item.overlay_input.media_path),
                item.media_fingerprint,
            )
        )
    return hashlib.sha256("\0".join(tokens).encode("utf-8")).hexdigest()


__all__ = [
    "ResolvedRenderOverlay",
    "chunk_overlay_cache_key",
    "chunk_overlay_inputs",
    "overlays_for_range",
    "overlays_for_slices",
    "resolve_project_render_overlays",
]
