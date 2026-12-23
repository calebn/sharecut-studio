"""The program's captions as pictures, drawn by the engine that burns them into an export (#6037)."""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_args import build_caption_picture_args
from podcast_mcp.engines.video_captions import (
    CaptionCue,
    CaptionLine,
    CaptionWord,
    iter_ass_cues,
    raised_margins,
    render_ass,
)
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media._video_render_captions import lower_thirds_on_canvas
from podcast_mcp.services.media.video_reframe import program_caption_cues, program_caption_style
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

_TIMEOUT_SEC = 15.0


@dataclass(frozen=True, slots=True)
class ProgramCaptionCue:
    """The lines on screen from *start_sec* until *end_sec* of the show."""

    start_sec: float
    end_sec: float
    lines: tuple[str, ...]
    #: The bottom margin that lifts it over a name title, 0 at its usual place.
    margin_v: int = 0


def program_caption_timing(
    project: EpisodeProject, aspect: AspectRatio
) -> tuple[ProgramCaptionCue, ...]:
    """The captions an export of the program shows at *aspect*, none while they are off."""
    if not project.timeline.program.captions.enabled:
        return ()
    style = program_caption_style(project, aspect)
    cues = program_caption_cues(project, style)
    titles = lower_thirds_on_canvas(project, (style.play_res_x, style.play_res_y, aspect))
    margins = raised_margins(cues, style, [title.keep_clear for title in titles])
    return tuple(
        ProgramCaptionCue(
            start / 100.0, end / 100.0, tuple(line.text for line in cue.lines), margin
        )
        for (cue, start, end), margin in zip(iter_ass_cues(cues), margins, strict=True)
    )


def draw_caption_picture(
    project: EpisodeProject,
    aspect: AspectRatio,
    lines: Sequence[str],
    *,
    margin_v: int = 0,
    ffmpeg_bin: str | None = None,
) -> bytes:
    """A see-through PNG of the whole frame with *lines* where an export puts them."""
    style = program_caption_style(project, aspect)
    if not 0 <= margin_v < style.play_res_y:
        raise CodedValueError("The caption would be outside the picture.", code="invalid_arguments")
    cue = CaptionCue(
        1, 0.0, 1.0, tuple(CaptionLine((CaptionWord(line, 0.0, 1.0),)) for line in lines)
    )
    try:
        bin_path = ffmpeg_bin if ffmpeg_bin is not None else resolve_ffmpeg()
    except FFmpegPairResolutionError:
        raise CodedValueError("ffmpeg is unavailable.", code="ffmpeg_unavailable") from None
    with tempfile.TemporaryDirectory(prefix="sharecut-caption-") as folder:
        script = Path(folder) / "caption.ass"
        script.write_text(render_ass((cue,), style, margins=(margin_v,)), encoding="utf-8")
        argv = build_caption_picture_args(
            script, width=style.play_res_x, height=style.play_res_y, ffmpeg_bin=bin_path
        )
        try:
            done = process.run(argv, capture_output=True, check=True, timeout=_TIMEOUT_SEC)
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            raise CodedValueError(
                "The caption picture could not be drawn.", code="caption_picture_failed"
            ) from exc
    return bytes(done.stdout)
