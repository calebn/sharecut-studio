"""What a review link shows on the timeline: which camera file, from where, how fast (VID-17).

The plan is made from the edit with the mapping export uses. A published version and a paused
link store it beside their frozen timeline, so later edits don't move the picture under them.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import astuple, dataclass, replace
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_cache import validate_quick_fp
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Camera, VideoStreamInfo
from podcast_mcp.services.media.video_review_picture import (
    REVIEW_PICTURE_ASPECT_RATIOS,
    ReviewPictureAspectRatio,
)
from podcast_mcp.util.coded_error import CodedValueError

_SAME_SEC = 1e-6
_AROUND_SEC = 0.05
_MAX_STORED_SEC = 7 * 24 * 3600.0
_CANONICAL_ASPECT_TARGETS: tuple[tuple[ReviewPictureAspectRatio, float], ...] = (
    ("16:9", 16.0 / 9.0),
    ("9:16", 9.0 / 16.0),
    ("1:1", 1.0),
    ("4:5", 4.0 / 5.0),
)


@dataclass(frozen=True, slots=True)
class PlanFile:
    """One camera file, by the key its cached previews are stored under."""

    fp: str
    duration_sec: float


@dataclass(frozen=True, slots=True)
class PicturePiece:
    """A stretch of the timeline that plays one camera file at one rate; rate 0 holds a frame."""

    start: float
    end: float
    camera_id: str
    media_id: str
    file_start: float
    rate: float

    def file_at(self, t: float) -> float:
        return self.file_start + (t - self.start) * self.rate


class StoredPicturePlan(TypedDict):
    """``PicturePlan`` in ``timeline.json``: each file and piece is its fields in order."""

    files: dict[str, tuple[Any, ...]]
    aspects: dict[str, ReviewPictureAspectRatio | None]
    pieces: list[tuple[Any, ...]]


@dataclass(frozen=True, slots=True)
class PicturePlan:
    files: Mapping[str, PlanFile]
    aspects: Mapping[str, ReviewPictureAspectRatio | None]
    pieces: tuple[PicturePiece, ...]

    def quick_fps(self) -> frozenset[str]:
        """Cache keys of the files the plan shows."""
        return frozenset(self.files[piece.media_id].fp for piece in self.pieces)

    def to_json(self) -> StoredPicturePlan:
        shown = {piece.media_id for piece in self.pieces}
        return {
            "files": {key: astuple(file) for key, file in self.files.items() if key in shown},
            "aspects": dict(self.aspects),
            "pieces": [astuple(piece) for piece in self.pieces],
        }

    @classmethod
    def from_json(cls, raw: object) -> PicturePlan:
        """Read a stored plan. A damaged one raises ``CodedValueError``."""
        try:
            if not isinstance(raw, Mapping):
                raise _damaged()
            files = {
                str(key): PlanFile(validate_quick_fp(fp), _stored_number(duration))
                for key, (fp, duration) in raw["files"].items()
            }
            pieces = tuple(
                PicturePiece(
                    _stored_number(start),
                    _stored_number(end),
                    str(cam),
                    str(media),
                    _stored_number(at),
                    _stored_number(rate),
                )
                for start, end, cam, media, at, rate in raw["pieces"]
            )
            aspects: dict[str, ReviewPictureAspectRatio | None] = {
                str(key): next((a for a in REVIEW_PICTURE_ASPECT_RATIOS if a == value), None)
                for key, value in raw["aspects"].items()
            }
            if any(piece.media_id not in files for piece in pieces):
                raise _damaged()
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
            raise _damaged() from exc
        return cls(files, aspects, pieces)


def _damaged() -> CodedValueError:
    return CodedValueError(
        "The published picture of this version cannot be read.", code="invalid_input"
    )


def _stored_number(raw: Any) -> float:
    value = float(raw)
    if not 0.0 <= value <= _MAX_STORED_SEC:
        raise _damaged()
    return value


def plan_review_picture(project: EpisodeProject) -> PicturePlan:
    """The picture of *project* as it is edited now."""
    if not project.timeline.cameras:
        return PicturePlan({}, {}, ())
    files = _camera_files(project)
    aspects: dict[str, ReviewPictureAspectRatio | None] = {}
    for cam in project.timeline.cameras:
        sources = (project.source_by_id(m.source_id) for m in cam.media if m.id in files)
        video = next((src.video for src in sources if src is not None), None)
        aspects[cam.id] = _derive_camera_aspect_ratio(cam, video)
    return PicturePlan(files, aspects, tuple(_picture_pieces(project, files)))


def frame_shown_at(shown: EpisodeProject | PicturePlan, at_sec: float) -> tuple[PlanFile, float]:
    """The camera file on screen at *at_sec* and the second of it. No picture there is refused."""
    if isinstance(shown, PicturePlan):
        files, pieces = shown.files, list(shown.pieces)
    else:
        # Just around the moment: a long episode is not planned whole for one frame.
        files = _camera_files(shown)
        pieces = _picture_pieces(shown, files, max(0.0, at_sec - _AROUND_SEC), at_sec + _AROUND_SEC)
    here = next((p for p in reversed(pieces) if p.start - _SAME_SEC <= at_sec), None)
    if here is None or at_sec > here.end + _SAME_SEC:
        raise CodedValueError("There is no picture at this moment.", code="not_found")
    file = files[here.media_id]
    return file, min(max(0.0, here.file_at(at_sec)), file.duration_sec)


def _derive_camera_aspect_ratio(
    cam: Camera, video: VideoStreamInfo | None
) -> ReviewPictureAspectRatio | None:
    if cam.framing_default is not None:
        aspect = cam.framing_default.aspect
        for candidate in REVIEW_PICTURE_ASPECT_RATIOS:
            if aspect == candidate:
                return candidate
    if video is None:
        return None
    disp_w, disp_h = effective_display_dimensions(video.width, video.height, video.rotation)
    ratio = disp_w / disp_h
    return min(_CANONICAL_ASPECT_TARGETS, key=lambda item: abs(math.log(ratio / item[1])))[0]


def _camera_files(project: EpisodeProject) -> Mapping[str, PlanFile]:
    """Camera files with a usable cache key and video facts, by camera media id."""
    src_by_id = {src.id: src for src in project.sources}
    files: dict[str, PlanFile] = {}
    for media in (m for cam in project.timeline.cameras for m in cam.media):
        src = src_by_id.get(media.source_id)
        raw_fp = src.storage.quick_fp if src is not None and src.storage is not None else None
        if src is None or src.video is None or not raw_fp:
            continue
        duration = src.duration_sec if src.duration_sec is not None else src.video.duration_sec
        if not math.isfinite(duration) or duration <= 0.0:
            continue
        try:
            files[media.id] = PlanFile(validate_quick_fp(raw_fp), duration)
        except CodedValueError:
            continue
    return files


def _picture_pieces(
    project: EpisodeProject,
    files: Mapping[str, PlanFile],
    start: float = 0.0,
    end: float = math.inf,
) -> list[PicturePiece]:
    """What the edited program shows, in timeline order. Stretches with no picture are left out."""
    timeline = SessionTimeline(project, frozen=True)
    starts = {
        media.id: src.video.start_pts_sec
        for cam in project.timeline.cameras
        for media in cam.media
        if (src := project.source_by_id(media.source_id)) is not None and src.video is not None
    }
    pieces: list[PicturePiece] = []
    for shown in timeline.picture_spans(start, min(end, timeline_duration_sec(project))):
        if shown.camera_id is None:
            continue
        for span in timeline.camera_spans(shown.camera_id, shown.start, shown.end):
            file = files.get(span.media_id) if isinstance(span, CameraSpan) else None
            if file is None or not isinstance(span, CameraSpan):
                continue
            piece = PicturePiece(
                span.timeline_start,
                span.timeline_end,
                span.camera_id,
                span.media_id,
                max(0.0, span.pts_start - starts[span.media_id]),
                span.scale,
            )
            last = pieces[-1] if pieces else None
            if last is not None and _plays_on(last, piece):
                pieces[-1] = replace(last, end=piece.end)
            else:
                pieces.append(piece)
    return pieces


def _plays_on(last: PicturePiece, piece: PicturePiece) -> bool:
    return (
        last.media_id == piece.media_id
        and last.rate == piece.rate
        and abs(last.end - piece.start) <= _SAME_SEC
        and abs(last.file_at(piece.start) - piece.file_start) <= _SAME_SEC
    )
