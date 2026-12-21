"""Shot/camera reframe, auto-reframe face pass, and captions service (VID-10, #6037).

All project mutations go atomically through ``submit_system_mutation`` and preserve
audio-only sovereignty (every operation refuses when ``project.timeline.cameras`` is
empty with ``CodedValueError(..., code="no_video")``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal, TypeVar

import numpy as np
from pydantic import ValidationError

from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.engines.utterance_runs import transcript_word_runs
from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionFormat,
    CaptionWord,
    build_caption_cues,
    captions_digest,
    default_caption_style,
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
from podcast_mcp.models.video import Aspect, Camera, CaptionSettings, FrameBox, Shot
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
_WIRE_ASPECTS: frozenset[str] = frozenset({"16:9", "9:16", "1:1"})
_FRAME_BOX_KEYS: frozenset[str] = frozenset({"aspect", "cx", "cy", "zoom"})
_T = TypeVar("_T")

__all__ = [
    "AutoReframeResult",
    "CaptionsConfigResult",
    "FaceDetection",
    "FaceLandmarks",
    "Point2D",
    "ReframeConfig",
    "ReframeUpdateResult",
    "RenderedCaptionsResult",
    "SampledFrameDetections",
    "auto_reframe_camera",
    "configure_program_captions",
    "render_project_captions",
    "set_camera_reframe",
    "set_shot_reframe",
]


@dataclass(frozen=True)
class ReframeUpdateResult:
    target_kind: Literal["camera", "shot"]
    target_id: str
    aspect: str | None
    cx: float | None
    cy: float | None
    zoom: float | None
    cleared: bool = False

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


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
    applied: bool

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "pixel_crop": dict(self.pixel_crop)}


@dataclass(frozen=True)
class CaptionsConfigResult:
    enabled: bool
    style_id: str | None
    max_lines: int

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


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
        raise _refuse(_NO_VIDEO_MSG, code="no_video")


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _refuse(f"{name} must be a non-empty string.")
    return value.strip()


def _find_camera(project: EpisodeProject, camera_id: str) -> Camera:
    cid = _require_nonempty_str(camera_id, "camera_id")
    cam = next((c for c in project.timeline.cameras if c.id == cid), None)
    if cam is None:
        raise _refuse(f"Camera {cid!r} is missing from this project.")
    return cam


def _find_shot(project: EpisodeProject, shot_id: str) -> Shot:
    sid = _require_nonempty_str(shot_id, "shot_id")
    shot = next((s for s in project.timeline.program.shots if s.id == sid), None)
    if shot is None:
        raise _refuse(f"Shot {sid!r} is missing from this project.")
    return shot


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


def _parse_frame_box(value: FrameBox | Mapping[str, Any]) -> FrameBox:
    if isinstance(value, FrameBox):
        return value.model_copy()
    if not isinstance(value, Mapping):
        raise _refuse("framing must be a FrameBox or mapping.")
    extra = {k for k in value if k not in _FRAME_BOX_KEYS}
    if extra:
        raise _refuse(f"Unknown framing keys: {', '.join(sorted(str(k) for k in extra))}.")
    if any(isinstance(value.get(k), bool) for k in ("cx", "cy", "zoom")):
        raise _refuse("framing numeric fields must be numbers, not bool.")
    try:
        return FrameBox.model_validate(dict(value))
    except ValidationError as exc:
        raise _refuse(f"Invalid framing parameters: {exc.errors()[0]['msg']}") from exc


def _parse_wire_aspect(value: object) -> Aspect:
    if not isinstance(value, str) or value.strip() not in _WIRE_ASPECTS:
        raise _refuse("aspect must be one of 16:9, 9:16, or 1:1.", code="invalid_aspect_ratio")
    clean = value.strip()
    if clean == "16:9":
        return "16:9"
    if clean == "9:16":
        return "9:16"
    return "1:1"


def _submit_mutation(
    ws: ProjectWorkspace,
    label_before: str,
    label_after: str,
    fn: Callable[[EpisodeProject], _T],
    *,
    operation: str,
) -> _T:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    return submit_system_mutation(
        ws,
        label_after,
        fn,
        mode="mutate",
        client_id="system:video_reframe",
        projection="full",
        history=SystemHistorySpec(before=label_before, after=label_after, operation=operation),
    )


def _summary_from_box(
    target_kind: Literal["camera", "shot"], target_id: str, box: FrameBox | None
) -> ReframeUpdateResult:
    if box is None:
        return ReframeUpdateResult(target_kind, target_id, None, None, None, None, cleared=True)
    return ReframeUpdateResult(target_kind, target_id, box.aspect, box.cx, box.cy, box.zoom)


def set_camera_reframe(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    framing: FrameBox | Mapping[str, Any] | None,
) -> ReframeUpdateResult:
    """Set or clear ``Camera.framing_default`` atomically on the project workspace."""
    _require_video(ws.project)
    cam = _find_camera(ws.project, camera_id)
    box = None if framing is None else _parse_frame_box(framing)

    def apply(project: EpisodeProject) -> FrameBox | None:
        live = _find_camera(project, cam.id)
        live.framing_default = box
        return live.framing_default

    saved = _submit_mutation(
        ws,
        f"reframe camera {cam.id}",
        f"reframed camera {cam.id}",
        apply,
        operation="set_camera_reframe",
    )
    return _summary_from_box("camera", cam.id, saved)


def _updated_shot_framing(
    existing: Mapping[Aspect, FrameBox] | None,
    framing: FrameBox | Mapping[Any, Any] | None,
    aspect: Aspect | None,
) -> tuple[dict[Aspect, FrameBox] | None, FrameBox | None]:
    current: dict[Aspect, FrameBox] = dict(existing) if existing else {}
    if framing is None:
        if aspect is None:
            return None, None
        clean_aspect = _parse_wire_aspect(aspect)
        current.pop(clean_aspect, None)
        return (current or None), None
    if isinstance(framing, FrameBox) or (isinstance(framing, Mapping) and "aspect" in framing):
        box = _parse_frame_box(framing)
        if aspect is not None and box.aspect != _parse_wire_aspect(aspect):
            raise _refuse(f"aspect {aspect!r} conflicts with framing.aspect {box.aspect!r}.")
        current[box.aspect] = box
        return current, box
    if not isinstance(framing, Mapping) or not framing:
        raise _refuse("framing map must be non-empty or None to clear.")
    if aspect is not None:
        raise _refuse("Do not pass 'aspect' alongside a multi-aspect framing map.")
    updated: dict[Aspect, FrameBox] = {}
    last_box: FrameBox | None = None
    for key, val in framing.items():
        wire_key = _parse_wire_aspect(key)
        box = _parse_frame_box(val)
        if box.aspect != wire_key:
            raise _refuse(f"framing key {wire_key!r} does not match box.aspect {box.aspect!r}.")
        updated[wire_key] = box
        last_box = box
    return updated, last_box


def set_shot_reframe(
    ws: ProjectWorkspace,
    *,
    shot_id: str,
    framing: FrameBox | Mapping[Any, Any] | None,
    aspect: Aspect | None = None,
) -> ReframeUpdateResult:
    """Set or clear per-shot framing overrides atomically on the project workspace."""
    _require_video(ws.project)
    shot = _find_shot(ws.project, shot_id)
    if aspect is not None:
        _parse_wire_aspect(aspect)
    next_map, reported_box = _updated_shot_framing(shot.framing, framing, aspect)

    def apply(project: EpisodeProject) -> None:
        live = _find_shot(project, shot.id)
        live.framing = next_map

    _submit_mutation(
        ws,
        f"reframe shot {shot.id}",
        f"reframed shot {shot.id}",
        apply,
        operation="set_shot_reframe",
    )
    return _summary_from_box("shot", shot.id, reported_box)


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
    apply_to_camera: bool = True,
    model_path: Path | str | None = None,
    frame_sampler: FrameSampler | None = None,
    face_detector: FaceDetector | None = None,
) -> AutoReframeResult:
    """Compute a robust YuNet landmark crop plan and optionally save it on the camera."""
    _require_video(ws.project)
    if not isinstance(apply_to_camera, bool):
        raise _refuse("apply_to_camera must be a bool.")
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
    if apply_to_camera and parsed_aspect not in _WIRE_ASPECTS:
        raise _refuse(
            "Persisted camera framing supports 16:9, 9:16, or 1:1.",
            code="invalid_aspect_ratio",
        )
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

    if apply_to_camera:
        wire_aspect = _parse_wire_aspect(parsed_aspect)
        box = FrameBox(aspect=wire_aspect, cx=cx, cy=cy, zoom=zoom)

        def apply(project: EpisodeProject) -> None:
            live = _find_camera(project, cam.id)
            live.framing_default = box

        _submit_mutation(
            ws,
            f"auto-reframe camera {cam.id}",
            f"auto-reframed camera {cam.id}",
            apply,
            operation="auto_reframe_camera",
        )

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
        applied=apply_to_camera,
    )


def configure_program_captions(
    ws: ProjectWorkspace,
    *,
    enabled: bool,
    style_id: str | None = None,
    max_lines: int | None = None,
) -> CaptionsConfigResult:
    """Update Format 2.22 ``program.captions`` atomically on the project workspace."""
    _require_video(ws.project)
    if not isinstance(enabled, bool):
        raise _refuse("enabled must be a bool.")
    clean_style: str | None = None
    if style_id is not None:
        clean_style = _require_nonempty_str(style_id, "style_id")
        if any(ch in clean_style for ch in (",", "{", "}", "\r", "\n")) or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in clean_style
        ):
            raise _refuse("style_id contains invalid ASS style characters.")
    cur_lines = ws.project.timeline.program.captions.max_lines
    next_lines = cur_lines if max_lines is None else max_lines
    if isinstance(next_lines, bool) or not isinstance(next_lines, int) or next_lines < 1:
        raise _refuse("max_lines must be an integer >= 1.")
    settings = CaptionSettings(enabled=enabled, style_id=clean_style, max_lines=next_lines)

    def apply(project: EpisodeProject) -> CaptionSettings:
        project.timeline.program.captions = settings
        return project.timeline.program.captions

    saved = _submit_mutation(
        ws,
        "configure captions",
        "configured captions",
        apply,
        operation="configure_program_captions",
    )
    return CaptionsConfigResult(saved.enabled, saved.style_id, saved.max_lines)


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


def render_project_captions(
    ws: ProjectWorkspace,
    *,
    fmt: CaptionFormat = "ass",
    aspect: AspectRatio = "16:9",
    width: int | None = None,
    height: int | None = None,
    highlight_active_word: bool = False,
) -> RenderedCaptionsResult:
    """Render kept transcript words through the episode timeline into ASS, SRT, or WebVTT."""
    _require_video(ws.project)
    if fmt not in ("ass", "srt", "vtt"):
        raise _refuse(f"unsupported caption format {fmt!r}; expected 'ass', 'srt', or 'vtt'")
    if not isinstance(aspect, str):
        raise _refuse("aspect must be a string.", code="invalid_aspect_ratio")
    if not isinstance(highlight_active_word, bool):
        raise _refuse("highlight_active_word must be a bool.")
    style = default_caption_style(
        aspect, width, height, highlight_active_word=highlight_active_word
    )
    cfg = ws.project.timeline.program.captions
    if cfg.style_id:
        style = replace(style, name=cfg.style_id)
    style = replace(style, max_lines=cfg.max_lines)
    words = _timeline_caption_words(ws.project)
    cues = build_caption_cues(
        words,
        config=CaptionChunkConfig(
            max_chars_per_line=style.max_chars_per_line, max_lines=cfg.max_lines
        ),
    )
    if fmt == "ass":
        text = render_ass(cues, style)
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
