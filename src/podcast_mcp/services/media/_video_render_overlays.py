"""Project media overlay (b-roll and still) resolution & cache fingerprinting (VID-11)."""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg.video_args import ChunkOverlayInput
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    PixelCrop,
    crop_dimensions_for_aspect,
)
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_render_sources import ResolvedSlice
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_head_tail
from podcast_mcp.util.project_state import file_revision_key

_OVERLAY_EPS = 1e-9
_ASPECT_TOL = 1e-3
_MEDIA_OVERLAY_KINDS = frozenset({"broll", "still"})


@dataclass(frozen=True)
class ResolvedRenderOverlay:
    """Validated project media overlay bound to contained file path, rect, crop & fingerprint."""

    overlay_input: ChunkOverlayInput
    media_fingerprint: str
    framing_sig: str


def _probe_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    idx = 2
    n = len(data)
    while idx + 9 < n:
        if data[idx] != 0xFF:
            break
        marker = data[idx + 1]
        idx += 2
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if seg_len >= 7:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return (w, h) if w > 0 and h > 0 else None
            break
        idx += seg_len
    return None


def _probe_webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """Extract canvas width/height from a RIFF WebP header (VP8 / VP8L / VP8X)."""
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    riff_size = struct.unpack_from("<I", data, 4)[0]
    if riff_size < 12:
        return None
    chunk_id = data[12:16]
    chunk_size = struct.unpack_from("<I", data, 16)[0]
    if chunk_size + 12 > riff_size:
        return None
    if chunk_id == b"VP8 ":
        if chunk_size < 10 or len(data) < 30:
            return None
        if (data[20] & 0x01) != 0 or data[23:26] != b"\x9d\x01\x2a":
            return None
        w = struct.unpack_from("<H", data, 26)[0] & 0x3FFF
        h = struct.unpack_from("<H", data, 28)[0] & 0x3FFF
        return (w, h) if w > 0 and h > 0 else None
    if chunk_id == b"VP8L":
        if chunk_size < 5 or len(data) < 25 or data[20] != 0x2F:
            return None
        bits = struct.unpack_from("<I", data, 21)[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (w, h)
    if chunk_id == b"VP8X":
        if chunk_size < 10 or len(data) < 30:
            return None
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return (w, h)
    return None


def _probe_image_dimensions(path: Path) -> tuple[int, int] | None:
    """Inspect common raster still headers (PNG/GIF/BMP/JPEG/WebP) without external deps."""
    try:
        with path.open("rb") as handle:
            head = handle.read(65_536)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
        w, h = struct.unpack(">II", head[16:24])
        return (w, h) if w > 0 and h > 0 else None
    if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
        w, h = struct.unpack("<HH", head[6:10])
        return (w, h) if w > 0 and h > 0 else None
    if head.startswith(b"BM") and len(head) >= 26:
        w, h_raw = struct.unpack("<ii", head[18:26])
        h = abs(h_raw)
        return (w, h) if w > 0 and h > 0 else None
    if head.startswith(b"\xff\xd8"):
        return _probe_jpeg_dimensions(head)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _probe_webp_dimensions(head)
    return None


def _resolve_overlay_crop(
    ov: Overlay,
    preset: _vp.VideoExportPreset,
    rect: _vo.OverlayRect,
    source_dims: tuple[int, int] | None,
) -> tuple[PixelCrop | None, str]:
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
    eff_w, eff_h = source_dims if source_dims is not None else (rect.width, rect.height)
    if eff_w < 2 or eff_h < 2:
        return None, framing_sig
    needs_crop = frame_box is not None or (
        source_dims is not None and abs((eff_w / eff_h) - (rect.width / rect.height)) > _ASPECT_TOL
    )
    if not needs_crop:
        return None, framing_sig
    zoom = frame_box.zoom if frame_box is not None else 1.0
    cx = frame_box.cx if frame_box is not None else 0.5
    cy = frame_box.cy if frame_box is not None else 0.5
    norm_w, norm_h = crop_dimensions_for_aspect(eff_w, eff_h, preset.aspect, zoom=zoom)
    origin_x = max(0.0, min(1.0 - norm_w, cx - 0.5 * norm_w))
    origin_y = max(0.0, min(1.0 - norm_h, cy - 0.5 * norm_h))
    crop = NormalizedRect(origin_x, origin_y, norm_w, norm_h).to_pixel_crop(eff_w, eff_h, align=2)
    return crop, framing_sig


def _resolve_one_overlay(
    ws: ProjectWorkspace,
    ws_root: Path,
    ov: Overlay,
    *,
    preset: _vp.VideoExportPreset,
    availability: _vp.PresetAvailability,
    span: tuple[float, float],
) -> ResolvedRenderOverlay:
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
    source_dims = (
        effective_display_dimensions(src.video.width, src.video.height, src.video.rotation)
        if src.video is not None
        else _probe_image_dimensions(media_path)
    )
    sw, sh = source_dims if source_dims is not None else (None, None)
    rect = _vo.resolve_overlay_rect(
        ov.kind,
        aspect=preset.aspect,
        canvas_width=availability.effective_width,
        canvas_height=availability.effective_height,
        fit_mode="cover",
        source_width=sw,
        source_height=sh,
    )
    crop, framing_sig = _resolve_overlay_crop(ov, preset, rect, source_dims)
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
    fingerprint = f"{file_revision_key(media_path)}:{sha256_head_tail(media_path)}"
    return ResolvedRenderOverlay(
        overlay_input=ChunkOverlayInput(
            overlay=eng_ov, media_path=media_path, rect=rect, crop=crop
        ),
        media_fingerprint=fingerprint,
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
    """Fold active overlays, geometry, crop & content fingerprints into chunk cache key."""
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
        crop_tok = "" if crop is None else f"{crop.x},{crop.y},{crop.width},{crop.height}"
        tokens.extend(
            (
                ov.overlay_id,
                ov.kind,
                str(ov.row),
                f"{ov.start_sec:.6f}",
                f"{ov.end_sec:.6f}",
                f"{src_start:.6f}",
                f"{rect.x},{rect.y},{rect.width},{rect.height}",
                crop_tok,
                str(item.overlay_input.media_path),
                item.media_fingerprint,
                item.framing_sig,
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
