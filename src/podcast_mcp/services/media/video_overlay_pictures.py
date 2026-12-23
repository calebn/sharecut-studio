"""One overlay as a picture, the way an export puts it over the show (#6045)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_args import (
    build_ass_picture_args,
    build_clip_picture_args,
    build_image_picture_args,
)
from podcast_mcp.engines.video_captions import default_caption_style
from podcast_mcp.engines.video_export_presets import ExportChunk
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.services.media._video_render_captions import (
    build_chunk_ass_text,
    lower_thirds_on_canvas,
)
from podcast_mcp.services.media._video_render_overlays import Canvas, resolve_overlay_media
from podcast_mcp.util.coded_error import CodedValueError

_ONE_SECOND = ExportChunk(0, 0, 1, 1, 0.0, 1.0, 1.0, "")


def draw_overlay_picture(
    project: EpisodeProject,
    ws_root: Path,
    overlay_id: str,
    aspect: AspectRatio,
    *,
    at_sec: float = 0.0,
    ffmpeg_bin: str | None = None,
) -> bytes:
    """A PNG of the whole frame with only this overlay, *at_sec* into it, before any fade.

    It is see-through where the overlay lets the show through.
    """
    overlay = next((o for o in project.timeline.program.overlays if o.id == overlay_id), None)
    if overlay is None:
        raise CodedValueError("The show has no such overlay.", code="unknown_overlay")
    style = default_caption_style(aspect)
    canvas: Canvas = (style.play_res_x, style.play_res_y, style.aspect)
    if overlay.kind == "lower_third":
        return _draw_title(project, overlay, canvas, ffmpeg_bin)
    return _draw_media(project, ws_root, overlay, canvas, at_sec, ffmpeg_bin)


def _draw_title(
    project: EpisodeProject, overlay: Overlay, canvas: Canvas, ffmpeg_bin: str | None
) -> bytes:
    title = next(t for t in lower_thirds_on_canvas(project, canvas) if t.overlay_id == overlay.id)
    # The app fades it itself.
    whole = replace(title, start_sec=0.0, end_sec=1.0, fade_ms=0)
    text = build_chunk_ass_text(None, [whole], None, _ONE_SECOND, geometry=canvas)

    def _build(ffmpeg: str, folder: Path, picture: Path) -> tuple[str, ...]:
        script = folder / "title.ass"
        script.write_text(text or "", encoding="utf-8")
        return build_ass_picture_args(
            script, picture, width=canvas[0], height=canvas[1], ffmpeg_bin=ffmpeg
        )

    return draw_picture(_build, ffmpeg_bin=ffmpeg_bin)


def _draw_media(
    project: EpisodeProject,
    ws_root: Path,
    overlay: Overlay,
    canvas: Canvas,
    at_sec: float,
    ffmpeg_bin: str | None,
) -> bytes:
    span = (overlay.start, overlay.end)
    item = resolve_overlay_media(project, ws_root, overlay, canvas, span).overlay_input

    def _build(ffmpeg: str, _folder: Path, picture: Path) -> tuple[str, ...]:
        crop, width, height = item.crop, item.rect.width, item.rect.height
        if overlay.kind == "still":
            return build_image_picture_args(
                item.media_path, picture, crop=crop, width=width, height=height, ffmpeg_bin=ffmpeg
            )
        moment = _moment_in_file(project, overlay, at_sec)
        return build_clip_picture_args(
            item.media_path,
            picture,
            moment,
            crop=crop,
            width=width,
            height=height,
            ffmpeg_bin=ffmpeg,
        )

    return draw_picture(_build, ffmpeg_bin=ffmpeg_bin)


def _moment_in_file(project: EpisodeProject, overlay: Overlay, at_sec: float) -> float:
    """*at_sec* into b-roll that runs out holds its last frame, as an export does."""
    source = project.source_by_id(overlay.ref)
    length = source.duration_sec if source is not None else None
    return min(at_sec, max(0.0, length - 0.1)) if length else at_sec
