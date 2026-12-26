"""One video render as a background job runs it: the whole program or one social clip."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_clip_range import AskedRange
from podcast_mcp.services.media._video_shown_camera import (
    program_picture_paths,
    shown_picture_paths,
)
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.video_render import (
    SocialClipRenderOptions,
    SocialClipRenderResult,
    VideoRenderOptions,
    VideoRenderResult,
    VideoRenderService,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.keep_awake import keep_awake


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
    """What to render: ``clip`` when set, else the whole program with ``program``."""

    program: VideoRenderOptions = field(default_factory=VideoRenderOptions)
    clip: SocialClipRequest | None = None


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


def check_video_export(ws: ProjectWorkspace, request: VideoExportRequest) -> None:
    """Refuse a request that can't be rendered, before any work starts."""
    service = VideoRenderService()
    clip = request.clip
    if clip is None:
        service.check_project_video(ws, request.program)
    else:
        service.check_project_social_clip(
            ws, clip.clip_id, clip.start_sec, clip.end_sec, clip.options
        )


def _shown(ws: ProjectWorkspace, clip: AskedRange | None) -> set[str]:
    if clip is not None:
        return shown_picture_paths(ws.project, *clip.now(ws.project))
    return program_picture_paths(ws.project)


@keep_awake()
def render_video_export(
    ws: ProjectWorkspace,
    request: VideoExportRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> VideoRenderResult | SocialClipRenderResult:
    """Render the request. A cancel stops FFmpeg itself, and a show's finished pieces stay cached."""
    clip = request.clip
    asked: AskedRange | None = None
    if clip is not None:
        asked = clip.asked or AskedRange.of(ws.project, clip.clip_id, clip.start_sec, clip.end_sec)
        start, end = asked.now(ws.project)
        clip = replace(clip, start_sec=start, end_sec=end)
        request = replace(request, clip=clip)
    check_video_export(ws, request)  # before anything is fetched from the bucket
    service = VideoRenderService()
    options = request.program if clip is None else clip.options
    fetched: set[str] | None = None
    # A download takes hours, and the export shows the edits made meanwhile.
    while (shown := _shown(ws, asked)) != fetched:
        restore_freed(
            ws,
            sound=options.master_audio_path is None,
            picture=shown,
            cancel_check=cancel_check,
        )
        fetched = shown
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
