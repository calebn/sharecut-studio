"""One video render as a background job runs it: the whole program, one social clip or every
approved one."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from podcast_mcp.engines.video_export_presets import get_export_preset
from podcast_mcp.export.names import refuse_existing
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_clip_range import AskedRange
from podcast_mcp.services.media._video_shown_camera import (
    program_picture_paths,
    shown_picture_paths,
)
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.video_clips_export import (
    SocialClipsRenderResult,
    approved_clip_files,
    approved_clips,
    check_approved_clips,
    render_approved_clips,
)
from podcast_mcp.services.media.video_render import (
    SocialClipRenderOptions,
    SocialClipRenderResult,
    VideoRenderOptions,
    VideoRenderResult,
    VideoRenderService,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.keep_awake import keep_awake
from podcast_mcp.util.workspace_paths import SourceReleasedError


@dataclass(frozen=True)
class SocialClipRequest:
    """A social clip to render, in timeline seconds."""

    clip_id: str
    start_sec: float
    end_sec: float
    options: SocialClipRenderOptions = field(default_factory=SocialClipRenderOptions)
    #: The range in the edit it was asked for in, which can be older than the one it renders.
    asked: AskedRange | None = None


@dataclass(frozen=True)
class VideoExportRequest:
    """What to render: every approved clip with ``all_clips``, or ``clip``, else the whole program
    with ``program``."""

    program: VideoRenderOptions = field(default_factory=VideoRenderOptions)
    clip: SocialClipRequest | None = None
    all_clips: SocialClipRenderOptions | None = None

    @property
    def label(self) -> str:
        if self.all_clips is not None:
            return "Render social clips"
        return "Render video" if self.clip is None else "Render social clip"


def social_clip_request(
    ws: ProjectWorkspace,
    clip_id: str,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
    options: SocialClipRenderOptions | None = None,
) -> SocialClipRequest:
    """The clip to render: a saved clip's own range, unless ``start_sec`` or ``end_sec`` says."""
    saved = next((c for c in ws.project.social_clip_candidates if c.id == clip_id), None)
    if saved is not None:
        start_sec = saved.start if start_sec is None else start_sec
        end_sec = saved.end if end_sec is None else end_sec
    if start_sec is None or end_sec is None:
        raise CodedValueError(
            f"No social clip named {clip_id!r}. Give a start and an end to export a new range.",
            code="social_clip_not_found",
        )
    return SocialClipRequest(
        clip_id,
        start_sec,
        end_sec,
        options or SocialClipRenderOptions(),
        asked=AskedRange.of(ws.project, clip_id, start_sec, end_sec),
    )


def video_export_request(
    ws: ProjectWorkspace,
    *,
    preset: str,
    clip_id: str | None,
    start_s: float | None,
    end_s: float | None,
    burn_captions: bool,
    mark_word: bool,
    all_clips: bool = False,
) -> VideoExportRequest:
    """What ``export_video_tool`` asks for. A clip video leaves the sound clip's sidecar alone."""
    if clip_id is None and not all_clips:
        return VideoExportRequest(program=VideoRenderOptions(preset_id=preset))
    options = SocialClipRenderOptions(
        preset_id=preset,
        burn_captions=burn_captions,
        highlight_active_word=mark_word,
        write_sidecar=False,
    )
    if clip_id is None:
        return VideoExportRequest(all_clips=options)
    clip = social_clip_request(ws, clip_id, start_sec=start_s, end_sec=end_s, options=options)
    return VideoExportRequest(clip=clip)


def held_video_export(ws: ProjectWorkspace, payload: Mapping[str, Any]) -> VideoExportRequest:
    """The render an ``ExportVideo`` request approves, with its range as it was asked for."""
    asked = {k: v for k, v in payload.items() if k not in ("files", "range")}
    request = video_export_request(ws, **asked)
    if request.clip is None:
        return request
    span = AskedRange.from_record(payload["range"])
    return replace(request, clip=replace(request.clip, asked=span))


def check_held_range(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
    """Refuse an ``ExportVideo`` request whose range plays other sound by now."""
    if payload["range"] is not None:
        AskedRange.from_record(payload["range"]).now(project)


def video_export_files(
    project: EpisodeProject, preset: str, clip_id: str | None, *, all_clips: bool = False
) -> list[Path]:
    """The MP4 a render of the show, or of ``clip_id``, writes, or those of all approved clips."""
    if all_clips:
        return approved_clip_files(project)
    if clip_id is None:
        return [project.export_dir() / f"{get_export_preset(preset).id}.mp4"]
    return [project.export_dir() / "clips" / f"{clip_id}.mp4"]


def check_video_export(ws: ProjectWorkspace, request: VideoExportRequest) -> None:
    """Refuse a request that can't be rendered, before any work starts."""
    if request.all_clips is not None:
        check_approved_clips(ws, request.all_clips)
        return
    service = VideoRenderService()
    clip = request.clip
    if clip is None:
        service.check_project_video(ws, request.program)
    else:
        span = (clip.start_sec, clip.end_sec)
        if clip.asked is not None:
            span = clip.asked.now(ws.project)
        service.check_project_social_clip(ws, clip.clip_id, *span, clip.options)


def _shown(ws: ProjectWorkspace, clip: AskedRange | None, *, all_clips: bool) -> set[str]:
    if all_clips:
        spans = [saved.span for saved in approved_clips(ws.project)]
        return set().union(*(shown_picture_paths(ws.project, *span) for span in spans))
    if clip is not None:
        return shown_picture_paths(ws.project, *clip.now(ws.project))
    return program_picture_paths(ws.project)


@keep_awake()
def restore_video_originals(
    ws: ProjectWorkspace,
    request: VideoExportRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> Mapping[str, str]:
    """Fetch the originals the render reads.

    With ``all_clips`` a picture that can't be fetched stops only the clips that show it, which
    the render refuses by name: this returns why, by stored path. Without the sound there is no
    clip at all.
    """
    clip = request.clip
    asked: AskedRange | None = None
    if clip is not None:
        asked = clip.asked or AskedRange.of(ws.project, clip.clip_id, clip.start_sec, clip.end_sec)
    options = request.all_clips or (request.program if clip is None else clip.options)
    all_clips = request.all_clips is not None
    fetched: set[str] | None = None
    why: Mapping[str, str] = {}
    # A download takes hours, and the export shows the edits made meanwhile.
    while (shown := _shown(ws, asked, all_clips=all_clips)) != fetched:
        fetch = partial(
            restore_freed,
            ws,
            sound=options.master_audio_path is None,
            cancel_check=cancel_check,
        )
        why = {}
        try:
            fetch(picture=shown)
        except SourceReleasedError as exc:
            if not all_clips:
                raise
            why = exc.why
            fetch()
        fetched = shown
    return why


@keep_awake()
def render_video_export(
    ws: ProjectWorkspace,
    request: VideoExportRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
    replaceable: Collection[str] | None = None,
) -> VideoRenderResult | SocialClipRenderResult | SocialClipsRenderResult:
    """Render the request. A cancel stops FFmpeg itself, and a show's finished pieces stay cached.

    ``replaceable`` names the files it may replace (``None``: any); another is refused before
    the render, or ``ExportFilesExistError`` if it appears during it.
    """
    if request.all_clips is not None:
        check_approved_clips(ws, request.all_clips)
        if replaceable is not None:
            refuse_existing(approved_clip_files(ws.project), replaceable)
        not_fetched = restore_video_originals(ws, request, cancel_check=cancel_check)
        return render_approved_clips(
            ws,
            request.all_clips,
            not_fetched=not_fetched,
            replaceable=replaceable,
            cancel_check=cancel_check,
        )
    clip = request.clip
    asked: AskedRange | None = None
    if clip is not None:
        asked = clip.asked or AskedRange.of(ws.project, clip.clip_id, clip.start_sec, clip.end_sec)
        start, end = asked.now(ws.project)
        clip = replace(clip, start_sec=start, end_sec=end)
        request = replace(request, clip=clip)
    check_video_export(ws, request)  # before anything is fetched from the bucket
    if replaceable is not None:
        options = request.program if clip is None else clip.options
        clip_id = None if clip is None else clip.clip_id
        [out] = video_export_files(ws.project, str(options.preset_id), clip_id)
        refuse_existing([out], replaceable)
        if out.name not in replaceable:
            if clip is None:
                request = replace(request, program=replace(request.program, new_only=True))
            else:
                clip = replace(clip, options=replace(clip.options, new_only=True))
                request = replace(request, clip=clip)
    restore_video_originals(ws, request, cancel_check=cancel_check)
    service = VideoRenderService()
    if clip is None or asked is None:
        return service.render_project_video(ws, request.program, cancel_check=cancel_check)
    return service.render_project_social_clip(
        ws,
        clip_id=clip.clip_id,
        start_sec=clip.start_sec,
        end_sec=clip.end_sec,
        options=clip.options,
        asked=asked,
        cancel_check=cancel_check,
    )
