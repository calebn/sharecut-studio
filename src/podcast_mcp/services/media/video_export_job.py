"""One video render as a background job runs it: the whole program or one social clip."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.video_render import (
    SocialClipRenderOptions,
    SocialClipRenderResult,
    VideoRenderOptions,
    VideoRenderResult,
    VideoRenderService,
)


@dataclass(frozen=True)
class SocialClipRequest:
    """A social clip to render, in timeline seconds."""

    clip_id: str
    start_sec: float
    end_sec: float
    options: SocialClipRenderOptions = field(default_factory=SocialClipRenderOptions)


@dataclass(frozen=True)
class VideoExportRequest:
    """What to render: ``clip`` when set, else the whole program with ``program``."""

    program: VideoRenderOptions = field(default_factory=VideoRenderOptions)
    clip: SocialClipRequest | None = None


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


def render_video_export(
    ws: ProjectWorkspace,
    request: VideoExportRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> VideoRenderResult | SocialClipRenderResult:
    """Render the request. A cancel stops FFmpeg itself, and finished pieces stay cached."""
    service = VideoRenderService()
    clip = request.clip
    options = request.program if clip is None else clip.options
    if options.master_audio_path is None:
        restore_freed(ws, cancel_check=cancel_check)
    if clip is None:
        return service.render_project_video(ws, request.program, cancel_check=cancel_check)
    return service.render_project_social_clip(
        ws,
        clip_id=clip.clip_id,
        start_sec=clip.start_sec,
        end_sec=clip.end_sec,
        options=clip.options,
        cancel_check=cancel_check,
    )
