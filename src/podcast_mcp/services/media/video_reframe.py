"""Camera framing, caption settings, outputs, auto framing and caption text (VID-10, #6037).

The ``apply_*`` functions change one project in place and say whether they changed it; the
document command handlers wrap them in a single undo step. ``auto_reframe_camera`` and
``render_project_captions`` only compute. A project with no cameras is refused with
``project_has_no_video``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, get_args

import numpy as np

from podcast_mcp.engines.timeline_render import heard_duration_sec
from podcast_mcp.engines.video_caption_looks import (
    with_caption_colors,
    with_caption_font,
    with_caption_look,
)
from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionFormat,
    CaptionStyle,
    CaptionWord,
    KeepClear,
    build_caption_cues,
    default_caption_style,
    raised_margins,
    render_ass,
    render_srt,
    render_vtt,
)
from podcast_mcp.engines.video_face_yunet import FaceDetection, FaceLandmarks, Point2D
from podcast_mcp.engines.video_reframe import (
    AspectRatio,
    ReframeConfig,
    SampledFrameDetections,
    crop_dimensions_for_aspect,
    parse_aspect_ratio,
    plan_shot_reframe,
)
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import (
    Aspect,
    Camera,
    CaptionSettings,
    FrameBox,
    ProgramOutput,
    Shot,
    VideoColors,
    VideoFont,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._newer_crop import keep_newer_crop
from podcast_mcp.services.media._video_export_paths import resolve_frame_box
from podcast_mcp.services.media._video_reframe_sample import (
    FaceDetector,
    FrameSampler,
    sample_camera_face_detections,
)
from podcast_mcp.util.coded_error import CodedValueError

_NO_VIDEO_MSG = "This project has no video."
_INVALID = "invalid_arguments"

__all__ = [
    "AutoFraming",
    "AutoReframeResult",
    "FaceDetection",
    "FaceLandmarks",
    "Point2D",
    "ReframeConfig",
    "RenderedCaptionsResult",
    "SampledFrameDetections",
    "apply_camera_framing",
    "apply_captions",
    "apply_colors",
    "apply_font",
    "apply_outputs",
    "auto_reframe_camera",
    "camera_of_shot",
    "find_auto_framing",
    "render_project_captions",
]


@dataclass(frozen=True)
class AutoReframeResult:
    camera_id: str
    aspect: str
    cx: float
    cy: float
    zoom: float
    source: str
    pixel_crop: Mapping[str, int]
    sampled_frames: int
    face_frames: int
    face_count_median: int
    split_recommended: bool
    outlier_count: int
    confidence: float

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "pixel_crop": dict(self.pixel_crop)}


@dataclass(frozen=True)
class AutoFraming:
    """What an auto-frame saw, and the ``SetShotFraming`` or ``SetCameraFraming`` fields that save it.

    ``payload`` is None when no face was clear enough: the crop then stays as it is. ``found`` is
    None when it did not look, as all of the picture shows.
    """

    found: AutoReframeResult | None
    payload: Mapping[str, Any] | None

    @property
    def why_unchanged(self) -> str:
        if self.found is None:
            return "All of the picture shows, so there is no crop to move"
        seen = "No clear face" if self.found.sampled_frames else "The camera's video can't be read"
        return f"{seen}, so the crop stays as it is"


@dataclass(frozen=True)
class RenderedCaptionsResult:
    fmt: CaptionFormat
    aspect: AspectRatio
    cue_count: int
    text: str


def _refuse(message: str, code: str = _INVALID) -> CodedValueError:
    return CodedValueError(message, code=code)


def require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _refuse(_NO_VIDEO_MSG, code="project_has_no_video")


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(f"{name} must be a non-empty string.")
    return value.strip()


def find_camera(project: EpisodeProject, camera_id: str) -> Camera:
    cid = _require_nonempty_str(camera_id, "camera_id")
    cam = next((c for c in project.timeline.cameras if c.id == cid), None)
    if cam is None:
        raise _refuse(f"No camera {cid!r}.", code="camera_not_found")
    return cam


def _camera_shot(project: EpisodeProject, camera: Camera, shot_id: str) -> Shot:
    for shot in project.timeline.program.shots:
        if shot.id == shot_id and camera.id in (shot.cam, *shot.also):
            return shot
    raise _refuse(f"Camera {camera.id!r} has no shot {shot_id!r}.", code="shot_not_found")


def camera_dimensions(project: EpisodeProject, camera: Camera) -> tuple[int, int]:
    for media in camera.media:
        source = project.source_by_id(media.source_id)
        if source is not None and source.video is not None:
            return source.video.shown_size
    raise _refuse(
        f"Camera {camera.id!r} has no probed video dimensions.",
        code="video_metadata_missing",
    )


def apply_camera_framing(
    project: EpisodeProject,
    camera_id: str,
    box: FrameBox | None,
    clear: Aspect | None,
    *,
    instead_of: FrameBox | None = None,
) -> bool:
    """Set one aspect's crop for the camera's shots that have none of their own, or remove it.

    One worked out over *instead_of* is refused once the camera shows another crop.
    """
    require_video(project)
    camera = find_camera(project, camera_id)
    if instead_of is not None:
        keep_newer_crop(camera.crop_for(instead_of.aspect), instead_of)
    framing = {k: v for k, v in (camera.framing or {}).items() if k != clear}
    if box is not None:
        framing[box.aspect] = box.over(camera.crop_for(box.aspect))
    changed = (camera.framing or {}) != framing
    camera.framing = framing or None
    return changed


def apply_captions(project: EpisodeProject, changes: Mapping[str, Any]) -> bool:
    """Change the caption settings ``changes`` names and keep the rest."""
    require_video(project)
    program = project.timeline.program
    wanted = CaptionSettings.model_validate({**program.captions.model_dump(), **changes})
    changed = program.captions != wanted
    program.captions = wanted
    return changed


def apply_colors(project: EpisodeProject, changes: Mapping[str, Any]) -> bool:
    """Change the show's colors that ``changes`` names and keep the rest; none resets them all."""
    require_video(project)
    program = project.timeline.program
    kept = program.colors.model_dump() if changes else {}
    wanted = VideoColors.model_validate({**kept, **changes})
    changed = program.colors != wanted
    program.colors = wanted
    return changed


def apply_font(project: EpisodeProject, font: VideoFont) -> bool:
    """Set the font of the show's name titles and captions."""
    require_video(project)
    program = project.timeline.program
    changed = program.font != font
    program.font = font
    return changed


def apply_outputs(project: EpisodeProject, rows: Sequence[Mapping[str, Any]]) -> bool:
    """Export the aspects named at the rates given and keep the rest; no row clears them all."""
    require_video(project)
    program = project.timeline.program
    named = {row["aspect"]: row for row in rows}
    kept = [
        ProgramOutput.model_validate({**out.model_dump(), **named.get(out.aspect, {})})
        for out in program.outputs
        if named
    ]
    held = {out.aspect for out in kept}
    wanted = kept + [
        ProgramOutput.model_validate({"id": aspect, **row})
        for aspect, row in named.items()
        if aspect not in held
    ]
    changed = program.outputs != wanted
    program.outputs = wanted
    return changed


def _outlier_axis_flags(values: Sequence[float], mad_scale: float) -> tuple[bool, ...]:
    arr = np.asarray(values, dtype=np.float64)
    if arr.size < 3:
        return tuple(False for _ in values)
    med = float(np.median(arr))
    abs_dev = np.abs(arr - med)
    mad = float(np.median(abs_dev))
    if mad <= 1e-6:
        return tuple(False for _ in values)
    threshold = mad_scale * 1.4826 * mad
    return tuple(bool(v > threshold) for v in abs_dev)


def _count_outliers(
    detections: Sequence[SampledFrameDetections],
    src_width: int,
    src_height: int,
    aspect: AspectRatio,
    cfg: ReframeConfig,
) -> int:
    crop_w, _ = crop_dimensions_for_aspect(src_width, src_height, aspect, zoom=cfg.zoom)
    xs: list[float] = []
    ys: list[float] = []
    for frame in detections:
        confident: list[FaceDetection] = [
            d for d in frame.detections if d.score >= cfg.min_confidence
        ]
        if not confident:
            continue
        ordered = sorted(confident, key=lambda d: (d.area, d.score), reverse=True)
        largest = ordered[0]
        prominent = [d for d in ordered if d.area >= largest.area * cfg.two_face_min_area_ratio]
        if len(prominent) >= 2:
            span = max(d.x2 for d in prominent[:2]) - min(d.x for d in prominent[:2])
            if span + cfg.two_face_margin <= crop_w:
                xs.append(
                    0.5
                    * (prominent[0].landmarks.eye_center_x + prominent[1].landmarks.eye_center_x)
                )
                ys.append(
                    0.5 * (prominent[0].landmarks.eye_line_y + prominent[1].landmarks.eye_line_y)
                )
                continue
        xs.append(largest.landmarks.eye_center_x)
        ys.append(largest.landmarks.eye_line_y)
    ox = _outlier_axis_flags(xs, cfg.outlier_mad_scale)
    oy = _outlier_axis_flags(ys, cfg.outlier_mad_scale)
    return sum(1 for fx, fy in zip(ox, oy, strict=True) if fx or fy)


def auto_reframe_camera(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    detections: Sequence[SampledFrameDetections] = (),
    aspect: AspectRatio = "9:16",
    shot_id: str | None = None,
    config: ReframeConfig | None = None,
    frame_sampler: FrameSampler | None = None,
    face_detector: FaceDetector | None = None,
) -> AutoReframeResult:
    """Compute a crop around the faces in *shot_id*, or in all the camera shows of the show.

    It saves nothing: ``SetShotFraming`` and ``SetCameraFraming`` do.
    """
    require_video(ws.project)
    if not isinstance(aspect, str):
        raise _refuse("aspect must be a string.", code="invalid_aspect_ratio")
    if config is not None and not isinstance(config, ReframeConfig):
        raise _refuse("config must be a ReframeConfig.", code="invalid_reframe_config")
    if frame_sampler is not None and not callable(frame_sampler):
        raise _refuse("frame_sampler must be callable or None.")
    if face_detector is not None and not callable(face_detector):
        raise _refuse("face_detector must be callable or None.")
    cam = find_camera(ws.project, camera_id)
    shot = None if shot_id is None else _camera_shot(ws.project, cam, shot_id)
    src_w, src_h = camera_dimensions(ws.project, cam)
    parsed_aspect = parse_aspect_ratio(aspect)
    cfg = config if config is not None else ReframeConfig()
    auto_sampled = not detections
    used_detections: Sequence[SampledFrameDetections] = (
        sample_camera_face_detections(
            ws,
            camera=cam,
            shot=shot,
            frame_sampler=frame_sampler,
            face_detector=face_detector,
        )
        if auto_sampled
        else detections
    )
    plan = plan_shot_reframe(
        used_detections,
        src_width=src_w,
        src_height=src_h,
        aspect=parsed_aspect,
        config=cfg,
    )
    base_w, _ = crop_dimensions_for_aspect(src_w, src_h, parsed_aspect, zoom=1.0)
    zoom = max(1.0, round(base_w / plan.crop.width, 6))
    cx = min(1.0, max(0.0, round(plan.crop.center_x, 6)))
    cy = min(1.0, max(0.0, round(plan.crop.center_y, 6)))
    outliers = _count_outliers(used_detections, src_w, src_h, parsed_aspect, cfg)
    result_source = "yunet" if (auto_sampled and plan.source == "face") else plan.source

    return AutoReframeResult(
        camera_id=cam.id,
        aspect=parsed_aspect,
        cx=cx,
        cy=cy,
        zoom=zoom,
        source=result_source,
        pixel_crop=plan.to_pixel_crop(src_w, src_h).to_dict(),
        sampled_frames=plan.sampled_frames,
        face_frames=plan.face_frames,
        face_count_median=plan.face_count_median,
        split_recommended=plan.split_recommended,
        outlier_count=outliers,
        confidence=plan.confidence,
    )


def find_auto_framing(
    ws: ProjectWorkspace,
    *,
    aspect: Aspect,
    camera_id: str | None = None,
    shot_id: str | None = None,
) -> AutoFraming:
    """Look for faces in one shot, or in all a camera shows, and say how to save the crop.

    The fields to save it name the crop it was found over, so that one set meanwhile stays.
    """
    require_video(ws.project)
    if (camera_id is None) == (shot_id is None):
        raise _refuse("Give a camera_id or a shot_id, not both.")
    if aspect not in get_args(Aspect):
        raise _refuse("aspect must be 16:9, 9:16 or 1:1.", code="invalid_aspect_ratio")
    if shot_id is None:
        own, camera = None, find_camera(ws.project, camera_id or "")
        target = {"camera_id": camera.id}
    else:
        shot = next((s for s in ws.project.timeline.program.shots if s.id == shot_id), None)
        if shot is None:
            raise _refuse(f"No shot {shot_id!r}.", code="shot_not_found")
        own, camera = shot.framing, find_camera(ws.project, shot.cam)
        target = {"shot_id": shot_id, "camera_id": camera.id}
    shown = resolve_frame_box(own, aspect, camera) or FrameBox(aspect=aspect)
    if shown.whole:
        return AutoFraming(None, None)
    found = auto_reframe_camera(ws, camera_id=camera.id, aspect=aspect, shot_id=shot_id)
    if found.source == "fallback":
        return AutoFraming(found, None)
    box = FrameBox.model_validate(
        {"aspect": found.aspect, "cx": found.cx, "cy": found.cy, "zoom": found.zoom}
    )
    instead_of = {"aspect": aspect, "cx": shown.cx, "cy": shown.cy, "zoom": shown.zoom}
    return AutoFraming(found, {**target, "framing": box.model_dump(), "instead_of": instead_of})


def camera_of_shot(ws: ProjectWorkspace, shot_id: str) -> str | None:
    """The camera a shot shows now, which a crop for the shot is meant for; None without the shot."""
    return next((s.cam for s in ws.project.timeline.program.shots if s.id == shot_id), None)


def _timeline_caption_words(project: EpisodeProject) -> tuple[CaptionWord, ...]:
    words: list[CaptionWord] = []
    for run, heard in heard_word_runs(project):
        for item in heard:
            text = " ".join(item.word.text.split())
            if text:
                # By track, since two people can have the same name.
                words.append(
                    CaptionWord(
                        text=text, start_sec=item.start, end_sec=item.end, speaker_id=run.track_id
                    )
                )
    words.sort(key=lambda w: (w.start_sec, w.end_sec))
    return tuple(words)


def program_caption_style(
    project: EpisodeProject,
    aspect: AspectRatio,
    width: int | None = None,
    height: int | None = None,
    *,
    highlight_active_word: bool = False,
    settings: CaptionSettings | None = None,
) -> CaptionStyle:
    """How the program's captions look at *aspect*, or would with other *settings*."""
    cfg = settings or project.timeline.program.captions
    style = default_caption_style(
        aspect, width, height, highlight_active_word=highlight_active_word
    )
    # Its name in the script stays: FFmpeg draws a style named "default" as its own.
    style = replace(style, max_lines=cfg.max_lines)
    program = project.timeline.program
    colors = program.colors
    return with_caption_colors(
        with_caption_look(with_caption_font(style, program.font), cfg.style_id),
        text=colors.text,
        box=colors.box,
        highlight=colors.highlight,
    )


def _styled_cues(words: Sequence[CaptionWord], style: CaptionStyle) -> tuple[CaptionCue, ...]:
    return build_caption_cues(
        words,
        config=CaptionChunkConfig(
            max_chars_per_line=style.max_chars_per_line, max_lines=style.max_lines
        ),
    )


def program_caption_cues(project: EpisodeProject, style: CaptionStyle) -> tuple[CaptionCue, ...]:
    """The cues an export of the program burns in with *style*."""
    return _ending_with_show(project, _styled_cues(_timeline_caption_words(project), style))


def _ending_with_show(
    project: EpisodeProject, cues: tuple[CaptionCue, ...]
) -> tuple[CaptionCue, ...]:
    """A short last answer stays up for a second, but not longer than the show."""
    end = heard_duration_sec(project)
    return tuple(
        replace(cue, end_sec=end) if cue.start_sec < end < cue.end_sec else cue for cue in cues
    )


def render_project_captions(
    ws: ProjectWorkspace,
    *,
    fmt: CaptionFormat = "ass",
    aspect: AspectRatio = "16:9",
    width: int | None = None,
    height: int | None = None,
    highlight_active_word: bool = False,
    keep_clear: Sequence[KeepClear] = (),
    window: tuple[float, float] | None = None,
) -> RenderedCaptionsResult:
    """Render kept transcript words through the episode timeline into ASS, SRT, or WebVTT.

    An ASS script lifts the captions over the rows in *keep_clear*. *window* keeps the words
    said mostly inside it, before they are put into lines.
    """
    require_video(ws.project)
    if fmt not in ("ass", "srt", "vtt"):
        raise _refuse(f"unsupported caption format {fmt!r}; expected 'ass', 'srt', or 'vtt'")
    if not isinstance(aspect, str):
        raise _refuse("aspect must be a string.", code="invalid_aspect_ratio")
    if not isinstance(highlight_active_word, bool):
        raise _refuse("highlight_active_word must be a bool.")
    style = program_caption_style(
        ws.project, aspect, width, height, highlight_active_word=highlight_active_word
    )
    words = _timeline_caption_words(ws.project)
    if window is not None:
        words = tuple(w for w in words if window[0] <= (w.start_sec + w.end_sec) / 2.0 < window[1])
    cues = _styled_cues(words, style)
    if window is None:
        cues = _ending_with_show(ws.project, cues)
    if fmt == "ass":
        text = render_ass(cues, style, margins=raised_margins(cues, style, keep_clear))
    elif fmt == "srt":
        text = render_srt(cues)
    else:
        text = render_vtt(cues)
    return RenderedCaptionsResult(fmt=fmt, aspect=style.aspect, cue_count=len(cues), text=text)
