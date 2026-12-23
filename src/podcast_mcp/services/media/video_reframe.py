"""Camera framing, caption settings, outputs, auto framing and caption text (VID-10, #6037).

The ``apply_*`` functions change one project in place and say whether they changed it; the
document command handlers wrap them in a single undo step. ``auto_reframe_camera`` and
``render_project_captions`` only compute. A project with no cameras is refused with
``project_has_no_video``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.engines.utterance_runs import transcript_word_runs
from podcast_mcp.engines.video_caption_looks import with_caption_colors, with_caption_look
from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionFormat,
    CaptionStyle,
    CaptionWord,
    KeepClear,
    build_caption_cues,
    captions_digest,
    default_caption_style,
    raised_margins,
    render_ass,
    render_srt,
    render_vtt,
)
from podcast_mcp.engines.video_face_yunet import FaceDetection, FaceLandmarks, Point2D
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.engines.video_reframe import (
    AspectRatio,
    ReframeConfig,
    SampledFrameDetections,
    crop_dimensions_for_aspect,
    parse_aspect_ratio,
    plan_shot_reframe,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Camera, CaptionSettings, FrameBox, ProgramOutput, VideoColors
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_reframe_sample import (
    FaceDetector,
    FrameSampler,
    resolve_yunet_model_path,
    sample_camera_face_detections,
)
from podcast_mcp.util.coded_error import CodedValueError

_NO_VIDEO_MSG = "This project has no video."
_INVALID = "invalid_arguments"

__all__ = [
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
    "apply_outputs",
    "auto_reframe_camera",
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
class RenderedCaptionsResult:
    fmt: CaptionFormat
    aspect: AspectRatio
    width: int
    height: int
    highlight_active_word: bool
    cue_count: int
    word_count: int
    captions_digest: str
    text: str

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


def _refuse(message: str, code: str = _INVALID) -> CodedValueError:
    return CodedValueError(message, code=code)


def _require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _refuse(_NO_VIDEO_MSG, code="project_has_no_video")


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(f"{name} must be a non-empty string.")
    return value.strip()


def _find_camera(project: EpisodeProject, camera_id: str) -> Camera:
    cid = _require_nonempty_str(camera_id, "camera_id")
    cam = next((c for c in project.timeline.cameras if c.id == cid), None)
    if cam is None:
        raise _refuse(f"No camera {cid!r}.", code="camera_not_found")
    return cam


def _camera_dimensions(project: EpisodeProject, camera: Camera) -> tuple[int, int]:
    for media in camera.media:
        source = project.source_by_id(media.source_id)
        if source is not None and source.video is not None:
            return effective_display_dimensions(
                source.video.width, source.video.height, source.video.rotation
            )
    raise _refuse(
        f"Camera {camera.id!r} has no probed video dimensions.",
        code="video_metadata_missing",
    )


def apply_camera_framing(project: EpisodeProject, camera_id: str, box: FrameBox | None) -> bool:
    """Set the crop a camera's shots use when they have none of their own, or clear it."""
    _require_video(project)
    camera = _find_camera(project, camera_id)
    changed = camera.framing_default != box
    camera.framing_default = box
    return changed


def apply_captions(project: EpisodeProject, changes: Mapping[str, Any]) -> bool:
    """Change the caption settings ``changes`` names and keep the rest."""
    _require_video(project)
    program = project.timeline.program
    wanted = CaptionSettings.model_validate({**program.captions.model_dump(), **changes})
    changed = program.captions != wanted
    program.captions = wanted
    return changed


def apply_colors(project: EpisodeProject, changes: Mapping[str, Any]) -> bool:
    """Change the show's colors that ``changes`` names and keep the rest; none resets them all."""
    _require_video(project)
    program = project.timeline.program
    kept = program.colors.model_dump() if changes else {}
    wanted = VideoColors.model_validate({**kept, **changes})
    changed = program.colors != wanted
    program.colors = wanted
    return changed


def apply_outputs(project: EpisodeProject, rows: Sequence[Mapping[str, Any]]) -> bool:
    """Export the aspects named at the rates given and keep the rest; no row clears them all."""
    _require_video(project)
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
    config: ReframeConfig | None = None,
    model_path: Path | str | None = None,
    frame_sampler: FrameSampler | None = None,
    face_detector: FaceDetector | None = None,
) -> AutoReframeResult:
    """Compute a robust YuNet landmark crop plan. ``SetCameraFraming`` saves one."""
    _require_video(ws.project)
    if not isinstance(aspect, str):
        raise _refuse("aspect must be a string.", code="invalid_aspect_ratio")
    if config is not None and not isinstance(config, ReframeConfig):
        raise _refuse("config must be a ReframeConfig.", code="invalid_reframe_config")
    if frame_sampler is not None and not callable(frame_sampler):
        raise _refuse("frame_sampler must be callable or None.")
    if face_detector is not None and not callable(face_detector):
        raise _refuse("face_detector must be callable or None.")
    if model_path is not None:
        resolve_yunet_model_path(model_path)
    cam = _find_camera(ws.project, camera_id)
    src_w, src_h = _camera_dimensions(ws.project, cam)
    parsed_aspect = parse_aspect_ratio(aspect)
    cfg = config if config is not None else ReframeConfig()
    auto_sampled = not detections
    used_detections: Sequence[SampledFrameDetections] = (
        sample_camera_face_detections(
            ws,
            camera=cam,
            display_size=(src_w, src_h),
            model_path=model_path,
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


def _timeline_caption_words(project: EpisodeProject) -> tuple[CaptionWord, ...]:
    st = SessionTimeline(project)
    words: list[CaptionWord] = []
    for run in transcript_word_runs(project):
        lane_clips = [
            clip for clip in project.clips if clip_plays_lane(project, clip, run.track_id)
        ]
        source_ids = project.equivalent_source_ids(run.track_id, run.source_id)
        bounds = [(w.start, w.end) for w in run.words]
        mapped = (
            st.map_word_spans(run.track_id, bounds)
            if not lane_clips and None in source_ids
            else st.map_placements_word_spans(run.track_id, source_ids, bounds)
        )
        speaker = run.speaker or run.track_id
        for word, spans in zip(run.words, mapped, strict=True):
            if word.ignored:
                continue
            text = " ".join(word.text.split())
            if spans and text:
                words.append(
                    CaptionWord(
                        text=text,
                        start_sec=float(spans[0][0]),
                        end_sec=float(spans[-1][1]),
                        speaker_id=speaker,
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
    colors = project.timeline.program.colors
    return with_caption_colors(
        with_caption_look(style, cfg.style_id),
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
    return _styled_cues(_timeline_caption_words(project), style)


def render_project_captions(
    ws: ProjectWorkspace,
    *,
    fmt: CaptionFormat = "ass",
    aspect: AspectRatio = "16:9",
    width: int | None = None,
    height: int | None = None,
    highlight_active_word: bool = False,
    keep_clear: Sequence[KeepClear] = (),
) -> RenderedCaptionsResult:
    """Render kept transcript words through the episode timeline into ASS, SRT, or WebVTT.

    An ASS script lifts the captions over the rows in *keep_clear*.
    """
    _require_video(ws.project)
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
    cues = _styled_cues(words, style)
    if fmt == "ass":
        text = render_ass(cues, style, margins=raised_margins(cues, style, keep_clear))
    elif fmt == "srt":
        text = render_srt(cues)
    else:
        text = render_vtt(cues)
    digest = captions_digest(cues, style, fmt=fmt)
    return RenderedCaptionsResult(
        fmt=fmt,
        aspect=style.aspect,
        width=style.play_res_x,
        height=style.play_res_y,
        highlight_active_word=highlight_active_word,
        cue_count=len(cues),
        word_count=len(words),
        captions_digest=digest,
        text=text,
    )
