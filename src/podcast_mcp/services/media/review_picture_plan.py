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
from podcast_mcp.engines.heard_audio import Span, without_spans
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
from podcast_mcp.services.media.review_picture_over import (
    PictureLayer,
    PictureOver,
    StoredPictureOver,
    hidden_spans,
    plan_captions,
    plan_picture_over,
    stacked,
)
from podcast_mcp.services.media.video_review_picture import (
    REVIEW_PICTURE_ASPECT_RATIOS,
    ReviewPictureAspectRatio,
)
from podcast_mcp.util.coded_error import CodedValueError

_SAME_SEC = 1e-6
_AROUND_SEC = 0.05
#: Before the end of a stretch. A picture is drawn from a moment a little later than asked for.
_LAST_FRAME_SEC = 0.003
#: As in the web app: the last frame of a file starts before its end.
_INSIDE_END_SEC = 0.01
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
    over: NotRequired[StoredPictureOver]


@dataclass(frozen=True, slots=True)
class PicturePlan:
    files: Mapping[str, PlanFile]
    #: The shape of the whole show, as an export makes it.
    shape: ReviewPictureAspectRatio
    #: Of every camera on screen, so those of a grid overlap. What b-roll hides is not among them.
    pieces: tuple[PicturePiece, ...]
    #: None on a version published before links showed grids and crops: it plays one camera at a
    #: time, all of its picture.
    frames: tuple[PictureFrame, ...] | None = None
    #: What lies over the cameras. The files of b-roll are among ``pieces`` too, by its key.
    over: PictureOver | None = None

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
        if self.over is not None:
            stored["over"] = self.over.to_json()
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
            over = PictureOver.from_json(raw["over"]) if "over" in raw else None
            if any(piece.media_id not in files for piece in pieces):
                raise _damaged()
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
            raise _damaged() from exc
        return cls(files, shape, pieces, frames, over)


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
    #: The b-roll that hides them all.
    clip: ShownTile | None = None
    #: The b-roll over it all that can be seen through, the uppermost last.
    over: tuple[PictureLayer, ...] = ()


def plan_review_picture(project: EpisodeProject, *, captions: bool = False) -> PicturePlan:
    """The picture of *project* as it is edited now.

    Its captions take a moment for a long show, so they are read only for *captions*, which a
    plan to store needs.
    """
    files = _camera_files(project)
    if not files:
        return PicturePlan(files, "16:9", (), ())
    pieces, stretches = _on_screen(project, files)
    shown = {cam_id for stretch in stretches for cam_id in stretch.cameras}
    cameras = [cam for cam in project.timeline.cameras if cam.id in shown]
    shape = _show_shape(_is_upright(project, cam) for cam in cameras)
    frames = tuple(_frames(project, stretches, shape))
    over = plan_picture_over(project) if frames else None
    if over is None:
        return PicturePlan(files, shape, tuple(pieces), frames)
    if captions:
        over = replace(over, cues=plan_captions(project, shape))
    return _with_over(PicturePlan(files, shape, tuple(pieces), frames), over)


def _with_over(plan: PicturePlan, over: PictureOver) -> PicturePlan:
    clips = {
        f"over:{ref}": PlanFile(clip.quick_fp, clip.duration_sec)
        for ref, clip in over.clips.items()
    }
    fills = over.fills()
    hidden = hidden_spans(fills)
    pieces = [part for piece in plan.pieces for part in _seen_parts(piece, hidden)]
    for layer in over.layers(plan.shape):
        above = hidden_spans(fills, layer.overlay)
        pieces += [part for piece in _clip_pieces(layer) for part in _seen_parts(piece, above)]
    return replace(plan, files={**plan.files, **clips}, pieces=tuple(pieces), over=over)


def _seen_parts(piece: PicturePiece, hidden: Sequence[Span]) -> Iterable[PicturePiece]:
    for start, end in without_spans((piece.start, piece.end), hidden):
        if end - start > _SAME_SEC:
            yield replace(piece, start=start, end=end, file_start=piece.file_at(start))


def _clip_pieces(layer: PictureLayer) -> list[PicturePiece]:
    """What b-roll plays of its file. Where that is shorter than the overlay, its last frame stays."""
    if layer.clip is None:
        return []
    overlay = layer.overlay
    last = max(0.0, layer.clip.duration_sec - _INSIDE_END_SEC)
    at = min(overlay.source_start, last)
    hold = min(overlay.end, overlay.start + last - at)
    media = f"over:{overlay.ref}"
    pieces = [
        PicturePiece(overlay.start, hold, layer.key, media, at, 1.0),
        PicturePiece(hold, overlay.end, layer.key, media, last, 0.0),
    ]
    return [piece for piece in pieces if piece.end - piece.start > _SAME_SEC]


def moment_shown_at(shown: EpisodeProject | PicturePlan, at_sec: float) -> ShownMoment:
    """The cameras on screen at *at_sec*, each at its second then. No picture there is refused."""
    plan = plan_at(shown, at_sec)
    here = [piece for piece in plan.pieces if _covers(piece, at_sec)]
    if plan.frames is None:
        frame = None
        tiles: list[PictureTile | None] = [None] if here else []
    else:
        # Where two meet, the later one shows.
        frame = next((f for f in reversed(plan.frames) if _covers(f, at_sec)), None)
        tiles = list(frame.tiles) if frame is not None else []
    clip, over = (None, ()) if plan.over is None else _clips_at(plan.over, plan.shape, at_sec)
    if clip is not None:
        here = [piece for piece in here if piece.camera_id == clip.key]
    if not tiles and clip is None:
        raise CodedValueError("There is no picture at this moment.", code="not_found")

    def shown_in(tile: PictureTile | None) -> ShownTile:
        piece = next(
            (p for p in reversed(here) if tile is None or p.camera_id == tile.camera_id), None
        )
        if piece is None:
            return ShownTile(tile, None)
        file = plan.files[piece.media_id]
        file_sec = min(max(0.0, piece.file_at(at_sec)), file.duration_sec)
        return ShownTile(tile, file, file_sec)

    return ShownMoment(
        plan.shape,
        tuple(map(shown_in, tiles)),
        shown_in(_clip_tile(clip)) if clip is not None else None,
        over,
    )


def _clips_at(
    over: PictureOver, shape: ReviewPictureAspectRatio, at_sec: float
) -> tuple[PictureLayer | None, tuple[PictureLayer, ...]]:
    """The uppermost b-roll at *at_sec* that hides the cameras, and those over it that don't."""
    up = [
        layer
        for layer in over.layers(shape)
        if layer.overlay.kind == "broll" and layer.overlay.start <= at_sec < layer.overlay.end
    ]
    up.sort(key=lambda layer: stacked(layer.overlay))
    hides = max((n for n, layer in enumerate(up) if not layer.see_through), default=-1)
    return up[hides] if hides >= 0 else None, tuple(up[hides + 1 :])


def _clip_tile(layer: PictureLayer) -> PictureTile:
    # One without its file has no picture, so its size says nothing.
    clip = layer.clip
    return _tile(layer.key, (clip.width, clip.height) if clip else (2, 2), layer.box)


def clip_played_at(plan: PicturePlan, layer: PictureLayer, into_sec: float) -> ShownTile | None:
    """What the show plays of the b-roll *layer* at *into_sec* into it.

    Where other b-roll hides it then, or it has ended, that is the nearest moment it shows.
    """
    pieces = sorted((p for p in plan.pieces if p.camera_id == layer.key), key=lambda p: p.start)
    if not pieces:
        return None
    at = layer.overlay.start + into_sec
    piece = next((piece for piece in pieces if at < piece.end - _LAST_FRAME_SEC), pieces[-1])
    at = max(piece.start, min(at, piece.end - _LAST_FRAME_SEC))
    file = plan.files[piece.media_id]
    return ShownTile(_clip_tile(layer), file, min(piece.file_at(at), file.duration_sec))


def _covers(part: PicturePiece | PictureFrame, at_sec: float) -> bool:
    return part.start - _SAME_SEC <= at_sec <= part.end + _SAME_SEC


def plan_at(shown: EpisodeProject | PicturePlan, at_sec: float) -> PicturePlan:
    """The plan of *shown*, for a project just the part around a moment: a long episode is not
    planned whole for one frame."""
    return shown if isinstance(shown, PicturePlan) else _plan_around(shown, at_sec)


def _plan_around(project: EpisodeProject, at_sec: float) -> PicturePlan:
    files = _camera_files(project)
    if not files:
        return PicturePlan(files, "16:9", (), ())
    around = (max(0.0, at_sec - _AROUND_SEC), at_sec + _AROUND_SEC)
    pieces, stretches = _on_screen(project, files, *around)
    upright = {_is_upright(project, cam) for cam in project.timeline.cameras}
    # Only a show with both kinds has to be seen whole to tell which of them it shows.
    shape = _show_shape(upright) if len(upright) == 1 else plan_review_picture(project).shape
    plan = PicturePlan(files, shape, tuple(pieces), tuple(_frames(project, stretches, shape)))
    covered = any(
        overlay.kind == "broll" and overlay.start <= at_sec < overlay.end
        for overlay in project.timeline.program.overlays
    )
    over = plan_picture_over(project) if covered else None
    return plan if over is None else _with_over(plan, over)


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
