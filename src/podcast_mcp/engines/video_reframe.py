"""Pure shot-level reframe planner and aspect-ratio crop geometry (VID-10, #6037).

Produces one compact ``ShotReframePlan`` per shot (never per-frame, respecting the
#6030 history budget):
- Exact aspect-ratio normalized crop rectangles for ``16:9``, ``9:16``, ``1:1``, ``4:5``
  with even-pixel FFmpeg/compositor conversion (``to_pixel_crop``).
- Eye-line rule-of-thirds headroom placement (~0.35 of crop height) using YuNet 5-point
  landmarks from :mod:`podcast_mcp.engines.video_face_yunet`.
- Robust median + MAD outlier trimming across sampled frames so single-frame false
  positives are ignored, plus deadband hysteresis so minor head nods stay steady.
- Multi-face handling: primary speaker focus (with optional horizontal speaker hint) and
  ``split_recommended=True`` when two comparable speakers cannot fit inside a portrait crop.
- Deterministic ``center_crop`` fallback (``source="fallback"``) when no confident faces appear.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from podcast_mcp.engines.video_face_yunet import FaceDetection, Point2D
from podcast_mcp.util.coded_error import CodedValueError

AspectRatio = Literal["16:9", "9:16", "1:1", "4:5"]
ReframeSource = Literal["face", "fallback"]

ASPECT_RATIO_VALUES: dict[AspectRatio, tuple[int, int]] = {
    "16:9": (16, 9),
    "9:16": (9, 16),
    "1:1": (1, 1),
    "4:5": (4, 5),
}
_ASPECT_LOOKUP: dict[str, AspectRatio] = {
    "16:9": "16:9",
    "9:16": "9:16",
    "1:1": "1:1",
    "4:5": "4:5",
}
_RECT_EPS = 1e-9


def parse_aspect_ratio(value: str) -> AspectRatio:
    """Validate and narrow a target aspect-ratio string."""
    matched = _ASPECT_LOOKUP.get(value.strip())
    if matched is not None:
        return matched
    allowed = ", ".join(ASPECT_RATIO_VALUES)
    raise CodedValueError(
        f"unsupported aspect ratio {value!r}; expected one of: {allowed}",
        code="invalid_aspect_ratio",
    )


def _validate_dimensions(src_width: int, src_height: int) -> None:
    if src_width <= 0 or src_height <= 0:
        raise CodedValueError(
            f"source dimensions must be positive, got {src_width}x{src_height}",
            code="invalid_frame_dimensions",
        )


def _round_aligned(value: float, align: int, *, upper: int) -> int:
    if align <= 1:
        return max(1, min(upper, round(value)))
    max_aligned = (upper // align) * align
    if max_aligned < align:
        return max(1, upper)
    rounded = round(value / align) * align
    return max(align, min(max_aligned, rounded))


def nearest_even(value: float) -> int:
    """The even number nearest to *value*, up where two are."""
    return math.floor(value / 2.0 + 0.5) * 2


def fit_inside(source: tuple[float, float], width: int, height: int) -> tuple[int, int, int, int]:
    """Where all of a *source* picture shows in an even *width* x *height*: x, y, width, height.

    It is as large as fits, in the middle, on even pixels. ``WholePicture`` has FFmpeg count the
    same way, and so does ``wholeRect`` in the web app (``contracts/video-plan.json``, ``fits``).
    """
    sw, sh = source
    w = max(2, min(width, nearest_even(height * sw / sh)))
    h = max(2, min(height, nearest_even(width * sh / sw)))
    return nearest_even((width - w) / 2), nearest_even((height - h) / 2), w, h


def _square_pixels(size: tuple[int, int] | None) -> str:
    return "" if size is None else f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1,"


@dataclass(frozen=True)
class PixelCrop:
    """Even-aligned integer pixel crop rectangle inside a source video frame."""

    x: int
    y: int
    width: int
    height: int
    #: The size a picture with oblong pixels gets first, as the crop counts in square ones.
    squared: tuple[int, int] | None = None

    def ffmpeg_filter(self) -> str:
        return f"{_square_pixels(self.squared)}crop={self.width}:{self.height}:{self.x}:{self.y}"

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True, slots=True)
class OverlayCrop:
    """The part of b-roll or a still to show, as large as *aspect* lets it be, then zoomed.

    FFmpeg works it out from the picture it decoded. That can be turned upright by an Exif
    note, so a size read from the file beforehand need not be the one it has.
    """

    aspect: AspectRatio
    cx: float = 0.5
    cy: float = 0.5
    zoom: float = 1.0
    #: As in :class:`PixelCrop`.
    squared: tuple[int, int] | None = None

    def ffmpeg_filter(self) -> str:
        """The ``crop`` filter, which itself keeps the box inside the picture."""
        w, h = ASPECT_RATIO_VALUES[self.aspect]
        return (
            f"{_square_pixels(self.squared)}crop=w=min(iw\\,ih*{w}/{h})/{self.zoom:.6f}:h=min(ih\\,iw*{h}/{w})/{self.zoom:.6f}"
            f":x=iw*{self.cx:.6f}-ow/2:y=ih*{self.cy:.6f}-oh/2"
        )


@dataclass(frozen=True, slots=True)
class WholePicture:
    """All of a picture, as large as it fits, in the middle of what it is drawn into.

    FFmpeg works it out from the picture it decoded, as for :class:`OverlayCrop`.
    """

    #: Whether the show stays in sight beside it, as for a logo that is itself see-through.
    see_through: bool = False
    #: As in :class:`PixelCrop`.
    squared: tuple[int, int] | None = None

    def scale_filter(self, width: int, height: int) -> str:
        """The ``scale`` to the size of :func:`fit_inside`."""
        w = f"max(2\\,min({width}\\,2*floor({height}*iw/ih/2+0.5)))"
        h = f"max(2\\,min({height}\\,2*floor({width}*ih/iw/2+0.5)))"
        return f"{_square_pixels(self.squared)}scale=w={w}:h={h}:flags=lanczos"

    def pad_filter(self, width: int, height: int) -> str:
        """What puts it in the middle, for after its colors are right."""
        color = "black@0" if self.see_through else "black"
        x, y = (f"2*floor((o{side}-i{side})/4+0.5)" for side in "wh")
        return f"pad=w={width}:h={height}:x={x}:y={y}:color={color}"

    def ffmpeg_filter(self) -> str:
        """Its part of a piece's cache key; the piece names the size it is drawn at."""
        return f"{_square_pixels(self.squared)}whole{'-see-through' if self.see_through else ''}"


@dataclass(frozen=True)
class NormalizedRect:
    """Clamped normalized ``[0.0, 1.0]`` crop rectangle."""

    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        vals = (self.x, self.y, self.width, self.height)
        if not all(math.isfinite(v) for v in vals):
            raise CodedValueError(
                f"crop rectangle values must be finite, got {vals}",
                code="invalid_crop_rect",
            )
        if self.width <= 0.0 or self.height <= 0.0:
            raise CodedValueError(
                f"crop width and height must be positive, got {self.width}x{self.height}",
                code="invalid_crop_rect",
            )
        if self.x < -_RECT_EPS or self.y < -_RECT_EPS:
            raise CodedValueError(
                f"crop origin must be >= 0, got ({self.x}, {self.y})",
                code="invalid_crop_rect",
            )
        if self.x + self.width > 1.0 + _RECT_EPS or self.y + self.height > 1.0 + _RECT_EPS:
            raise CodedValueError(
                f"crop rectangle exceeds [0, 1] bounds: {vals}",
                code="invalid_crop_rect",
            )

    @property
    def center_x(self) -> float:
        return self.x + 0.5 * self.width

    @property
    def center_y(self) -> float:
        return self.y + 0.5 * self.height

    def to_pixel_crop(self, src_width: int, src_height: int, *, align: int = 2) -> PixelCrop:
        """Convert to aligned (default even) pixel coordinates strictly inside the source frame."""
        _validate_dimensions(src_width, src_height)
        if align <= 0:
            raise CodedValueError(f"align must be positive, got {align}", code="invalid_crop_rect")
        pw = _round_aligned(self.width * src_width, align, upper=src_width)
        ph = _round_aligned(self.height * src_height, align, upper=src_height)
        max_x = max(0, src_width - pw)
        max_y = max(0, src_height - ph)
        raw_x = (
            round((self.x * src_width) / align) * align if align > 1 else round(self.x * src_width)
        )
        raw_y = (
            round((self.y * src_height) / align) * align
            if align > 1
            else round(self.y * src_height)
        )
        max_aligned_x = (max_x // align) * align if align > 1 else max_x
        max_aligned_y = (max_y // align) * align if align > 1 else max_y
        px = max(0, min(max_aligned_x, raw_x))
        py = max(0, min(max_aligned_y, raw_y))
        return PixelCrop(x=px, y=py, width=pw, height=ph)

    def to_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NormalizedRect:
        try:
            return cls(
                x=float(data["x"]),
                y=float(data["y"]),
                width=float(data["width"]),
                height=float(data["height"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CodedValueError(
                f"invalid crop rectangle payload: {exc}",
                code="invalid_crop_rect",
            ) from exc


def crop_dimensions_for_aspect(
    src_width: int,
    src_height: int,
    aspect: AspectRatio,
    *,
    zoom: float = 1.0,
) -> tuple[float, float]:
    """Compute maximal (or zoomed) normalized ``(width, height)`` matching ``aspect`` in pixels."""
    _validate_dimensions(src_width, src_height)
    parsed = parse_aspect_ratio(aspect)
    if not math.isfinite(zoom) or zoom < 1.0:
        raise CodedValueError(f"zoom must be finite and >= 1.0, got {zoom}", code="invalid_zoom")
    aw, ah = ASPECT_RATIO_VALUES[parsed]
    target_ratio = aw / ah
    source_ratio = src_width / src_height
    if target_ratio <= source_ratio:
        norm_h = 1.0 / zoom
        norm_w = (target_ratio / source_ratio) / zoom
    else:
        norm_w = 1.0 / zoom
        norm_h = (source_ratio / target_ratio) / zoom
    return min(1.0, norm_w), min(1.0, norm_h)


def center_crop_rect(
    src_width: int,
    src_height: int,
    aspect: AspectRatio,
    *,
    zoom: float = 1.0,
) -> NormalizedRect:
    """Deterministic centered crop rectangle matching ``aspect``."""
    norm_w, norm_h = crop_dimensions_for_aspect(src_width, src_height, aspect, zoom=zoom)
    return NormalizedRect(
        x=max(0.0, 0.5 * (1.0 - norm_w)),
        y=max(0.0, 0.5 * (1.0 - norm_h)),
        width=norm_w,
        height=norm_h,
    )


def crop_rect_around(
    src_width: int, src_height: int, aspect: AspectRatio, center: Point2D, *, zoom: float = 1.0
) -> NormalizedRect:
    """The crop with its middle at *center*, or as near to it as the picture lets it be."""
    width, height = crop_dimensions_for_aspect(src_width, src_height, aspect, zoom=zoom)
    x = min(max(0.0, center.x - 0.5 * width), max(0.0, 1.0 - width))
    y = min(max(0.0, center.y - 0.5 * height), max(0.0, 1.0 - height))
    return NormalizedRect(x=x, y=y, width=width, height=height)


def rect_for_anchor(
    src_width: int,
    src_height: int,
    aspect: AspectRatio,
    anchor: Point2D,
    *,
    eye_line_ratio: float = 0.35,
    zoom: float = 1.0,
) -> NormalizedRect:
    """Build a clamped crop centering ``anchor.x`` and placing ``anchor.y`` at ``eye_line_ratio``."""
    if not 0.0 < eye_line_ratio < 1.0:
        raise CodedValueError(
            f"eye_line_ratio must lie strictly within (0, 1), got {eye_line_ratio}",
            code="invalid_reframe_config",
        )
    norm_w, norm_h = crop_dimensions_for_aspect(src_width, src_height, aspect, zoom=zoom)
    raw_x = anchor.x - 0.5 * norm_w
    raw_y = anchor.y - eye_line_ratio * norm_h
    x = min(max(0.0, raw_x), max(0.0, 1.0 - norm_w))
    y = min(max(0.0, raw_y), max(0.0, 1.0 - norm_h))
    return NormalizedRect(x=x, y=y, width=norm_w, height=norm_h)


@dataclass(frozen=True)
class SampledFrameDetections:
    """Face detections observed on one sampled frame of a shot."""

    time_sec: float
    detections: tuple[FaceDetection, ...]


@dataclass(frozen=True)
class ReframeConfig:
    """Tuning knobs for shot-level reframe planning."""

    eye_line_ratio: float = 0.35
    min_confidence: float = 0.6
    deadband_x: float = 0.04
    deadband_y: float = 0.04
    outlier_mad_scale: float = 2.5
    two_face_min_area_ratio: float = 0.35
    two_face_margin: float = 0.08
    min_valid_frames: int = 1
    zoom: float = 1.0

    def __post_init__(self) -> None:
        if not 0.0 < self.eye_line_ratio < 1.0:
            raise CodedValueError(
                "eye_line_ratio must lie in (0, 1)", code="invalid_reframe_config"
            )
        if not 0.0 <= self.min_confidence <= 1.0:
            raise CodedValueError(
                "min_confidence must lie in [0, 1]", code="invalid_reframe_config"
            )
        if self.deadband_x < 0.0 or self.deadband_y < 0.0:
            raise CodedValueError("deadband must be non-negative", code="invalid_reframe_config")
        if self.min_valid_frames <= 0:
            raise CodedValueError(
                "min_valid_frames must be positive", code="invalid_reframe_config"
            )
        if not math.isfinite(self.zoom) or self.zoom < 1.0:
            raise CodedValueError("zoom must be finite and >= 1.0", code="invalid_reframe_config")


@dataclass(frozen=True)
class ShotReframePlan:
    """One compact static framing plan for a whole shot (never per-frame)."""

    aspect: AspectRatio
    crop: NormalizedRect
    source: ReframeSource
    sampled_frames: int
    face_frames: int
    face_count_median: int
    split_recommended: bool
    primary_anchor: Point2D | None
    confidence: float

    def to_pixel_crop(self, src_width: int, src_height: int, *, align: int = 2) -> PixelCrop:
        return self.crop.to_pixel_crop(src_width, src_height, align=align)

    def to_dict(self) -> dict[str, Any]:
        return {
            "aspect": self.aspect,
            "crop": self.crop.to_dict(),
            "source": self.source,
            "sampled_frames": self.sampled_frames,
            "face_frames": self.face_frames,
            "face_count_median": self.face_count_median,
            "split_recommended": self.split_recommended,
            "primary_anchor": self.primary_anchor.to_dict() if self.primary_anchor else None,
            "confidence": self.confidence,
        }


def _robust_median(values: Sequence[float], mad_scale: float) -> float:
    arr = np.asarray(values, dtype=np.float64)
    med = float(np.median(arr))
    if arr.size < 3:
        return med
    abs_dev = np.abs(arr - med)
    mad = float(np.median(abs_dev))
    if mad <= 1e-6:
        return med
    threshold = mad_scale * 1.4826 * mad
    inliers = arr[abs_dev <= threshold]
    return float(np.median(inliers)) if inliers.size > 0 else med


def _select_frame_anchor(
    faces: Sequence[FaceDetection],
    crop_width: float,
    cfg: ReframeConfig,
    speaker_hint_x: float | None,
) -> tuple[Point2D, float, bool]:
    ordered = sorted(faces, key=lambda d: (d.area, d.score), reverse=True)
    largest = ordered[0]
    prominent = [d for d in ordered if d.area >= largest.area * cfg.two_face_min_area_ratio]

    split_needed = False
    if len(prominent) >= 2:
        left_edge = min(d.x for d in prominent[:2])
        right_edge = max(d.x2 for d in prominent[:2])
        span = right_edge - left_edge
        if span + cfg.two_face_margin > crop_width:
            split_needed = True
        elif speaker_hint_x is None:
            mid_x = 0.5 * (
                prominent[0].landmarks.eye_center_x + prominent[1].landmarks.eye_center_x
            )
            mid_y = 0.5 * (prominent[0].landmarks.eye_line_y + prominent[1].landmarks.eye_line_y)
            conf = 0.5 * (prominent[0].score + prominent[1].score)
            return Point2D(x=mid_x, y=mid_y), conf, False

    if speaker_hint_x is not None:
        chosen = min(prominent, key=lambda d: abs(d.landmarks.eye_center_x - speaker_hint_x))
    else:
        chosen = largest
    anchor = Point2D(x=chosen.landmarks.eye_center_x, y=chosen.landmarks.eye_line_y)
    return anchor, chosen.score, split_needed


def within_deadband(a: NormalizedRect, b: NormalizedRect, cfg: ReframeConfig) -> bool:
    """Whether two crops are so alike that a change from one to the other only jitters."""
    return (
        abs(a.width - b.width) <= 1e-4
        and abs(a.height - b.height) <= 1e-4
        and abs(a.center_x - b.center_x) <= cfg.deadband_x
        and abs(a.center_y - b.center_y) <= cfg.deadband_y
    )


def plan_shot_reframe(
    frames: Sequence[SampledFrameDetections],
    *,
    src_width: int,
    src_height: int,
    aspect: AspectRatio,
    config: ReframeConfig | None = None,
    speaker_hint_x: float | None = None,
    previous_crop: NormalizedRect | None = None,
) -> ShotReframePlan:
    """Aggregate sampled face detections into one static, outlier-resistant shot framing plan."""
    _validate_dimensions(src_width, src_height)
    parsed_aspect = parse_aspect_ratio(aspect)
    cfg = config if config is not None else ReframeConfig()
    if speaker_hint_x is not None and not 0.0 <= speaker_hint_x <= 1.0:
        raise CodedValueError(
            f"speaker_hint_x must lie in [0.0, 1.0], got {speaker_hint_x}",
            code="invalid_reframe_config",
        )

    crop_w, _ = crop_dimensions_for_aspect(src_width, src_height, parsed_aspect, zoom=cfg.zoom)
    anchors_x: list[float] = []
    anchors_y: list[float] = []
    scores: list[float] = []
    face_counts: list[int] = []
    split_votes = 0

    for frame in frames:
        confident = [d for d in frame.detections if d.score >= cfg.min_confidence]
        face_counts.append(len(confident))
        if not confident:
            continue
        anchor, conf, split_needed = _select_frame_anchor(confident, crop_w, cfg, speaker_hint_x)
        anchors_x.append(anchor.x)
        anchors_y.append(anchor.y)
        scores.append(conf)
        if split_needed:
            split_votes += 1

    sampled = len(frames)
    face_frames = len(anchors_x)
    count_median = round(float(np.median(face_counts))) if face_counts else 0

    if face_frames < cfg.min_valid_frames:
        fallback = center_crop_rect(src_width, src_height, parsed_aspect, zoom=cfg.zoom)
        return ShotReframePlan(
            aspect=parsed_aspect,
            crop=fallback,
            source="fallback",
            sampled_frames=sampled,
            face_frames=face_frames,
            face_count_median=count_median,
            split_recommended=False,
            primary_anchor=None,
            confidence=0.0,
        )

    med_x = _robust_median(anchors_x, cfg.outlier_mad_scale)
    med_y = _robust_median(anchors_y, cfg.outlier_mad_scale)
    primary = Point2D(x=med_x, y=med_y)
    candidate = rect_for_anchor(
        src_width,
        src_height,
        parsed_aspect,
        primary,
        eye_line_ratio=cfg.eye_line_ratio,
        zoom=cfg.zoom,
    )
    final_crop = candidate
    if previous_crop is not None and within_deadband(candidate, previous_crop, cfg):
        final_crop = previous_crop
    split_recommended = split_votes * 2 >= face_frames
    return ShotReframePlan(
        aspect=parsed_aspect,
        crop=final_crop,
        source="face",
        sampled_frames=sampled,
        face_frames=face_frames,
        face_count_median=count_median,
        split_recommended=split_recommended,
        primary_anchor=primary,
        confidence=float(np.median(scores)),
    )
