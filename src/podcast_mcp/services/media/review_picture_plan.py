"""What a review link shows on the timeline: which camera files, from where, how fast, and
where each is in the picture (VID-17).

The plan is made from the edit with the mapping export uses. A published version and a paused
link store it beside their frozen timeline, so later edits don't move the picture under them.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass, replace
from itertools import pairwise
from typing import Any, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_cache import validate_quick_fp
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Camera, FrameBox, Shot
from podcast_mcp.services.media._video_export_paths import (
    normalize_shot_cameras,
    resolve_frame_box,
)
from podcast_mcp.services.media._video_shown_camera import shot_framing
from podcast_mcp.services.media.video_review_picture import (
    REVIEW_PICTURE_ASPECT_RATIOS,
    ReviewPictureAspectRatio,
)
from podcast_mcp.util.coded_error import CodedValueError

_SAME_SEC = 1e-6
_AROUND_SEC = 0.05
_MAX_STORED_SEC = 7 * 24 * 3600.0
_MAX_SIDE = 1 << 16
#: What versions published before ``shape`` keep of an upright camera.
_UPRIGHT_ASPECTS = ("9:16", "4:5")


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


@dataclass(frozen=True, slots=True)
class PictureTile:
    """One camera of a frame: the size of its picture, and the part of it that shows."""

    camera_id: str
    width: int
    height: int
    cx: float = 0.5
    cy: float = 0.5
    zoom: float = 1.0
    #: All of the picture shows, with room beside it, and not the crop.
    whole: bool = False


@dataclass(frozen=True, slots=True)
class PictureFrame:
    """A stretch of the timeline with the same cameras in the same places, the lead one first."""

    start: float
    end: float
    tiles: tuple[PictureTile, ...]


class StoredPicturePlan(TypedDict):
    """``PicturePlan`` in ``timeline.json``: each file, piece, frame and tile is its fields in order."""

    files: dict[str, tuple[Any, ...]]
    shape: ReviewPictureAspectRatio
    pieces: list[tuple[Any, ...]]
    frames: NotRequired[list[tuple[Any, ...]]]


@dataclass(frozen=True, slots=True)
class PicturePlan:
    files: Mapping[str, PlanFile]
    #: The shape of the whole show, as an export makes it.
    shape: ReviewPictureAspectRatio
    #: Of every camera on screen, so those of a grid overlap.
    pieces: tuple[PicturePiece, ...]
    #: None on a version published before links showed grids and crops: it plays one camera at a
    #: time, all of its picture.
    frames: tuple[PictureFrame, ...] | None = None

    def quick_fps(self) -> frozenset[str]:
        """Cache keys of the files the plan shows."""
        return frozenset(self.files[piece.media_id].fp for piece in self.pieces)

    def to_json(self) -> StoredPicturePlan:
        shown = {piece.media_id for piece in self.pieces}
        stored: StoredPicturePlan = {
            "files": {key: astuple(file) for key, file in self.files.items() if key in shown},
            "shape": self.shape,
            "pieces": [astuple(piece) for piece in self.pieces],
        }
        if self.frames is not None:
            stored["frames"] = [astuple(frame) for frame in self.frames]
        return stored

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
            shape = _stored_shape(raw, pieces)
            frames = None
            if "frames" in raw:
                frames = tuple(
                    PictureFrame(
                        _stored_number(start),
                        _stored_number(end),
                        tuple(_stored_tile(*tile) for tile in tiles),
                    )
                    for start, end, tiles in raw["frames"]
                )
            if any(piece.media_id not in files for piece in pieces):
                raise _damaged()
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
            raise _damaged() from exc
        return cls(files, shape, pieces, frames)


def _damaged() -> CodedValueError:
    return CodedValueError(
        "The published picture of this version cannot be read.", code="invalid_input"
    )


def _stored_number(raw: Any) -> float:
    value = float(raw)
    if not 0.0 <= value <= _MAX_STORED_SEC:
        raise _damaged()
    return value


def _stored_tile(
    camera_id: Any, width: Any, height: Any, cx: Any, cy: Any, zoom: Any, whole: Any
) -> PictureTile:
    box = FrameBox(aspect="16:9", cx=cx, cy=cy, zoom=zoom, whole=whole)
    if not (0 < int(width) < _MAX_SIDE and 0 < int(height) < _MAX_SIDE):
        raise _damaged()
    return _tile(str(camera_id), (int(width), int(height)), box)


def _tile(camera_id: str, size: tuple[int, int], box: FrameBox | None) -> PictureTile:
    if box is None:
        return PictureTile(camera_id, *size)
    return PictureTile(camera_id, *size, box.cx, box.cy, box.zoom, box.whole)


def _stored_shape(
    raw: Mapping[str, Any], pieces: tuple[PicturePiece, ...]
) -> ReviewPictureAspectRatio:
    if "shape" in raw:
        stored = raw["shape"]
        for shape in REVIEW_PICTURE_ASPECT_RATIOS:
            if shape == stored:
                return shape
        raise _damaged()
    aspects = raw["aspects"]
    return _show_shape(aspects.get(piece.camera_id) in _UPRIGHT_ASPECTS for piece in pieces)


def _show_shape(upright: Iterable[bool]) -> ReviewPictureAspectRatio:
    """A show is wide, as an export makes it, unless every camera it shows is upright."""
    cameras = list(upright)
    return "9:16" if cameras and all(cameras) else "16:9"


@dataclass(frozen=True, slots=True)
class ShownTile:
    """A camera on screen at one moment. Without *file* it has no preview to show there."""

    #: None for a version that says nothing of its place: all of its picture shows.
    tile: PictureTile | None
    file: PlanFile | None
    file_sec: float = 0.0


@dataclass(frozen=True, slots=True)
class ShownMoment:
    shape: ReviewPictureAspectRatio
    tiles: tuple[ShownTile, ...]


def plan_review_picture(project: EpisodeProject) -> PicturePlan:
    """The picture of *project* as it is edited now."""
    files = _camera_files(project)
    if not files:
        return PicturePlan(files, "16:9", (), ())
    pieces, stretches = _on_screen(project, files)
    shown = {cam_id for stretch in stretches for cam_id in stretch.cameras}
    cameras = [cam for cam in project.timeline.cameras if cam.id in shown]
    shape = _show_shape(_is_upright(project, cam) for cam in cameras)
    return PicturePlan(files, shape, tuple(pieces), tuple(_frames(project, stretches, shape)))


def moment_shown_at(shown: EpisodeProject | PicturePlan, at_sec: float) -> ShownMoment:
    """The cameras on screen at *at_sec*, each at its second then. No picture there is refused."""
    plan = shown if isinstance(shown, PicturePlan) else _plan_around(shown, at_sec)
    here = [piece for piece in plan.pieces if _covers(piece, at_sec)]
    if plan.frames is None:
        frame = None
        tiles: list[PictureTile | None] = [None] if here else []
    else:
        # Where two meet, the later one shows.
        frame = next((f for f in reversed(plan.frames) if _covers(f, at_sec)), None)
        tiles = list(frame.tiles) if frame is not None else []
    if not tiles:
        raise CodedValueError("There is no picture at this moment.", code="not_found")
    out = []
    for tile in tiles:
        piece = next(
            (p for p in reversed(here) if tile is None or p.camera_id == tile.camera_id), None
        )
        if piece is None:
            out.append(ShownTile(tile, None))
            continue
        file = plan.files[piece.media_id]
        file_sec = min(max(0.0, piece.file_at(at_sec)), file.duration_sec)
        out.append(ShownTile(tile, file, file_sec))
    return ShownMoment(plan.shape, tuple(out))


def _covers(part: PicturePiece | PictureFrame, at_sec: float) -> bool:
    return part.start - _SAME_SEC <= at_sec <= part.end + _SAME_SEC


def _plan_around(project: EpisodeProject, at_sec: float) -> PicturePlan:
    """The plan just around a moment: a long episode is not planned whole for one frame."""
    files = _camera_files(project)
    if not files:
        return PicturePlan(files, "16:9", (), ())
    around = (max(0.0, at_sec - _AROUND_SEC), at_sec + _AROUND_SEC)
    pieces, stretches = _on_screen(project, files, *around)
    upright = {_is_upright(project, cam) for cam in project.timeline.cameras}
    # Only a show with both kinds has to be seen whole to tell which of them it shows.
    shape = _show_shape(upright) if len(upright) == 1 else plan_review_picture(project).shape
    return PicturePlan(files, shape, tuple(pieces), tuple(_frames(project, stretches, shape)))


def _is_upright(project: EpisodeProject, cam: Camera) -> bool:
    """Whether *cam* was filmed upright, and has no crop for a wide show."""
    if cam.framing and "16:9" in cam.framing:
        return False
    sources = (project.source_by_id(media.source_id) for media in cam.media)
    sizes = [src.video.shown_size for src in sources if src is not None and src.video is not None]
    return bool(sizes) and all(height > width for width, height in sizes)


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


@dataclass(frozen=True, slots=True)
class _Stretch:
    """A stretch with the same cameras on screen, the lead one first, and where each goes on
    in another of its files."""

    start: float
    end: float
    cameras: Mapping[str, Sequence[tuple[float, str]]]


def _on_screen(
    project: EpisodeProject,
    files: Mapping[str, PlanFile],
    start: float = 0.0,
    end: float = math.inf,
) -> tuple[list[PicturePiece], list[_Stretch]]:
    """What the edited program shows, in timeline order. Stretches with no picture are left out."""
    timeline = SessionTimeline(project, frozen=True)
    starts = {
        media.id: src.video.start_pts_sec
        for cam in project.timeline.cameras
        for media in cam.media
        if (src := project.source_by_id(media.source_id)) is not None and src.video is not None
    }
    pieces: list[PicturePiece] = []
    stretches: list[_Stretch] = []
    last: dict[str, int] = {}
    for shown in timeline.picture_spans(start, min(end, timeline_duration_sec(project))):
        if shown.camera_id is None:
            continue
        cameras: dict[str, list[tuple[float, str]]] = {}
        for camera_id in normalize_shot_cameras(shown.camera_id, shown.also):
            media = cameras[camera_id] = []
            for span in timeline.camera_spans(camera_id, shown.start, shown.end):
                if not isinstance(span, CameraSpan):
                    continue
                media.append((span.timeline_start, span.media_id))
                if span.media_id not in files:
                    continue
                piece = PicturePiece(
                    span.timeline_start,
                    span.timeline_end,
                    camera_id,
                    span.media_id,
                    max(0.0, span.pts_start - starts[span.media_id]),
                    span.scale,
                )
                before = last.get(camera_id)
                if before is not None and _plays_on(pieces[before], piece):
                    pieces[before] = replace(pieces[before], end=piece.end)
                else:
                    last[camera_id] = len(pieces)
                    pieces.append(piece)
        stretches.append(_Stretch(shown.start, shown.end, cameras))
    return pieces, stretches


def _frames(
    project: EpisodeProject, stretches: Iterable[_Stretch], shape: ReviewPictureAspectRatio
) -> list[PictureFrame]:
    """Where each camera is in the picture, as an export places and crops it."""
    cameras = {cam.id: cam for cam in project.timeline.cameras}
    sizes = {
        media.id: src.video.shown_size
        for cam in project.timeline.cameras
        for media in cam.media
        if (src := project.source_by_id(media.source_id)) is not None and src.video is not None
    }
    shots = sorted(project.timeline.program.shots, key=lambda shot: shot.start)
    shot_starts = [shot.start for shot in shots]
    frames: list[PictureFrame] = []
    for stretch in stretches:
        first = max(0, bisect_right(shot_starts, stretch.start) - 1)
        inside = shots[first : bisect_right(shot_starts, stretch.end)]
        edges = {
            *(at for media in stretch.cameras.values() for at, _ in media),
            *(at for shot in inside for at in (shot.start, shot.end)),
        }
        cuts = sorted(at for at in edges if stretch.start < at < stretch.end)
        for lo, hi in pairwise((stretch.start, *cuts, stretch.end)):
            shot = _shot_at(inside, (lo + hi) / 2.0)
            tiles = tuple(
                _tile(
                    camera_id,
                    sizes[_media_at(media, lo)],
                    resolve_frame_box(shot_framing(shot, camera_id), shape, cameras[camera_id]),
                )
                for camera_id, media in stretch.cameras.items()
                if media
            )
            last = frames[-1] if frames else None
            if last is not None and last.tiles == tiles and lo - last.end <= _SAME_SEC:
                frames[-1] = replace(last, end=hi)
            else:
                frames.append(PictureFrame(lo, hi, tiles))
    return frames


def _shot_at(shots: Iterable[Shot], at_sec: float) -> Shot | None:
    return next((shot for shot in shots if shot.start <= at_sec < shot.end), None)


def _media_at(media: Sequence[tuple[float, str]], at_sec: float) -> str:
    """The file of a camera at *at_sec*, or its first one where that comes a moment later."""
    return next((name for start, name in reversed(media) if start <= at_sec), media[0][1])


def _plays_on(last: PicturePiece, piece: PicturePiece) -> bool:
    return (
        last.media_id == piece.media_id
        and last.rate == piece.rate
        and abs(last.end - piece.start) <= _SAME_SEC
        and abs(last.file_at(piece.start) - piece.file_start) <= _SAME_SEC
    )
