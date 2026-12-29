from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from itertools import accumulate, chain, islice, pairwise
from typing import TYPE_CHECKING, Literal

from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    Shot,
    SourceRecording,
)
from podcast_mcp.models.video import SyncStep
from podcast_mcp.util.coded_error import CodedKeyError

if TYPE_CHECKING:
    from podcast_mcp.engines.session_timeline import TimelineClipSpan

HOLD_LAST_FRAME_MAX_SEC = 0.5
CONTINUITY_TOL_SEC = 1e-6
#: Two recordings of one person say where they start to a few milliseconds. A picture that jumps
#: by less than a frame doesn't show it.
_RUNS_ON_SEC = 0.04
PAD_SOURCE_PREFIXES = ("room-tone-", "synth-room-tone-")
_EDGE = 1e-9
#: More than any rounding of a time in a show.
_WIDER_SEC = 1e-3

HoleReason = Literal["no_lead_clip", "no_lead_source", "unsynced", "outside_media", "long_gap"]
FrameHow = Literal["mapped", "continuity", "hold"]
PictureKind = Literal["frame", "hold", "angle", "no_camera"]


@dataclass(frozen=True)
class CameraFrame:
    camera_id: str
    media_id: str
    pts_sec: float
    lead_source_id: str
    how: FrameHow
    seam: bool = False


@dataclass(frozen=True)
class Hole:
    camera_id: str
    reason: HoleReason


@dataclass(frozen=True)
class Picture:
    kind: PictureKind
    camera_id: str | None
    frame: CameraFrame | None
    #: The other cameras of the shot that have a picture, beside it in the frame.
    also: tuple[str, ...] = ()


@dataclass(frozen=True)
class PictureSpan:
    start: float
    end: float
    kind: PictureKind
    camera_id: str | None
    also: tuple[str, ...] = ()


@dataclass(frozen=True)
class CameraSpan:
    timeline_start: float
    timeline_end: float
    media_id: str
    pts_start: float
    scale: float
    how: FrameHow
    seam_at: float | None
    camera_id: str
    lead_source_id: str

    def pts_at(self, t: float) -> float:
        return self.pts_start + (t - self.timeline_start) * self.scale

    def timeline_at(self, pts: float) -> float:
        return self.timeline_start + (pts - self.pts_start) / self.scale


@dataclass(frozen=True)
class HoleSpan:
    timeline_start: float
    timeline_end: float
    hole: Hole


@dataclass(frozen=True)
class _Piece:
    start: float
    end: float
    lead: str | None
    src: float
    scale: float
    origin: int

    def src_at(self, t: float) -> float:
        return self.src + (t - self.start) / self.scale

    def cut(self, start: float, end: float) -> _Piece:
        return replace(self, start=start, end=end, src=self.src_at(start))

    @property
    def shift_start(self) -> float:
        return self.start - self.src

    @property
    def shift_end(self) -> float:
        return self.end - self.src_at(self.end)


@dataclass(frozen=True)
class _Map:
    start: float
    end: float
    lead: str | None
    src: float
    rate: float
    how: FrameHow
    seam_at: float | None = None
    hole: HoleReason | None = None

    def lead_at(self, t: float) -> float:
        return self.src + (t - self.start) * self.rate


@dataclass(frozen=True, slots=True)
class _SyncedFile:
    """One file of a camera, lined up with one recording of its lane."""

    media: CameraMedia
    row: CameraSync
    window: tuple[float, float]
    pauses: tuple[tuple[float, float], ...]
    #: It plays nothing outside these seconds of the recording. They are a little wide.
    first: float
    last: float


@dataclass(frozen=True, slots=True)
class _SyncedFiles:
    rows: tuple[CameraSync, ...]
    usable: tuple[_SyncedFile, ...]
    unsynced: bool


@dataclass(frozen=True)
class _Lane:
    camera: Camera
    pieces: tuple[_Piece, ...]
    starts: tuple[float, ...]
    ranges: dict[str, tuple[float, float]]
    #: By recording. A camera can have a file for every few minutes, and every look at the
    #: picture asks for them.
    files: dict[str, _SyncedFiles] = field(default_factory=dict)
    #: By two recordings, how much more the second one's clock reads, where a file tells.
    apart: dict[tuple[str, str], float | None] = field(default_factory=dict)


@dataclass(frozen=True)
class _Pick:
    media: CameraMedia
    row: CameraSync
    steps: float
    pts: float


def _camera_of(project: EpisodeProject, camera: Camera | str) -> Camera:
    if isinstance(camera, Camera):
        return camera
    found = next((c for c in project.timeline.cameras if c.id == camera), None)
    if found is None:
        raise CodedKeyError(f"unknown camera {camera}", code="camera_not_found")
    return found


def _sync_leads(camera: Camera) -> frozenset[str]:
    return frozenset(row.lead_source_id for media in camera.media for row in media.sync)


def _lead_of(project: EpisodeProject, track_id: str, source_id: str | None) -> str | None:
    if source_id is not None and project.source_by_id(source_id) is not None:
        return source_id
    track = project.track_by_id(track_id)
    path = track.media.path if track is not None and track.media is not None else None
    if not path:
        return None
    return next((s.id for s in project.sources if s.path == path), None)


def _is_pad(lead: str | None, leads: frozenset[str]) -> bool:
    return lead is not None and lead not in leads and lead.startswith(PAD_SOURCE_PREFIXES)


def _disjoint(pieces: Iterable[_Piece]) -> list[_Piece]:
    ordered = sorted(pieces, key=lambda p: (p.start, p.end))
    edges = sorted({edge for p in ordered for edge in (p.start, p.end)})
    out: list[_Piece] = []
    active: list[_Piece] = []
    nxt = 0
    for lo, hi in pairwise(edges):
        while nxt < len(ordered) and ordered[nxt].start <= lo:
            active.append(ordered[nxt])
            nxt += 1
        active = [p for p in active if p.end > lo]
        if not active:
            continue
        top = active[-1]
        last = out[-1] if out else None
        if last is not None and last.origin == top.origin and last.end == lo:
            out[-1] = replace(last, end=hi)
        else:
            out.append(top.cut(lo, hi))
    return out


def _media_ranges(project: EpisodeProject, camera: Camera) -> dict[str, tuple[float, float]]:
    ranges: dict[str, tuple[float, float]] = {}
    for media in camera.media:
        source = project.source_by_id(media.source_id)
        if source is not None and source.video is not None:
            start = source.video.start_pts_sec
            ranges[media.id] = (start, start + source.video.duration_sec)
    return ranges


def _whole_recording(project: EpisodeProject, track_id: str) -> list[_Piece]:
    """What a lane without clips plays, as a render has it: its whole recording from 0."""
    track = project.track_by_id(track_id)
    if track is None or track.timeline_empty or track.media is None:
        return []
    source = next((s for s in project.sources if s.path == track.media.path), None)
    end = track.media.duration_sec or (source.duration_sec if source is not None else None)
    return [_Piece(0.0, end, source.id if source is not None else None, 0.0, 1.0, 0)] if end else []


def camera_syncs(project: EpisodeProject, camera: Camera) -> dict[str, list[CameraSync]]:
    """By file, the syncs that line *camera* up with the lane it follows. A file without is left out.

    A sync with a recording that the lane doesn't play is from when the camera followed another
    track. A part of a recorded take keeps its own while no lane plays that take, unless another
    part is in step with a lane that the camera left.
    """
    lane = camera.follows_track_id
    uses = {(clip.track_id, clip.source_id) for clip in project.timeline.clips}
    plays = {(track_id, _lead_of(project, track_id, source_id)) for track_id, source_id in uses}
    leads = {lead for track_id, lead in plays if track_id == lane} or {
        piece.lead for piece in _whole_recording(project, lane)
    }
    # None stays: no sync is for a recording that the project doesn't know.
    leads = {lead for lead in leads if not (lead or "").startswith(PAD_SOURCE_PREFIXES)}
    played = {lead for _, lead in plays}

    def left(file: CameraMedia) -> bool:
        landed = {row.lead_source_id for row in file.landed_sync}
        other = {row.lead_source_id for row in file.sync} - landed
        # Where one clip of a take was put on another track, the rest of the take is still here.
        away = landed & played if landed.isdisjoint(leads) else set()
        return bool(away or other & (played - leads))

    moved = any(left(file) for file in camera.media)

    def fits(media: CameraMedia, lead: str) -> bool:
        unused_take = media.kind == "segment" and not moved and lead not in played
        return not leads or lead in leads or unused_take

    rows = {
        media.id: [row for row in media.sync if row.usable and fits(media, row.lead_source_id)]
        for media in camera.media
    }
    return {media_id: found for media_id, found in rows.items() if found}


def _build_lane(
    project: EpisodeProject, camera: Camera, spans: Sequence[TimelineClipSpan]
) -> _Lane:
    leads = _sync_leads(camera)
    pieces: list[_Piece] = []
    for index, span in enumerate(spans):
        if span.timeline_end - span.timeline_start <= _EDGE:
            continue
        lead = _lead_of(project, span.clip.track_id, span.clip.source_id)
        if _is_pad(lead, leads):
            continue
        pieces.append(
            _Piece(
                span.timeline_start,
                span.timeline_end,
                lead,
                span.source_start,
                span.clip.time_scale,
                index,
            )
        )
    if not spans:
        pieces = _whole_recording(project, camera.follows_track_id)
    disjoint = _disjoint(pieces)
    return _Lane(
        camera,
        tuple(disjoint),
        tuple(p.start for p in disjoint),
        _media_ranges(project, camera),
    )


def _continuous(lane: _Lane, before: _Piece, after: _Piece) -> bool:
    """Whether the camera rolls on from *before* to *after*: no time was cut out between them.

    They can also be two recordings that one file of the camera was made beside.
    """
    if before.lead is None or after.lead is None:
        return False
    jump = before.shift_end - after.shift_start
    if before.lead == after.lead:
        return abs(jump) <= CONTINUITY_TOL_SEC
    apart = _apart(lane, before.lead, after.lead)
    return apart is not None and abs(jump - apart) <= _RUNS_ON_SEC


def _apart(lane: _Lane, one: str, other: str) -> float | None:
    if (one, other) not in lane.apart:
        ends = {file.media.id: file for file in _synced_files(lane, one).usable}
        lane.apart[one, other] = next(
            (
                row_lead_sec(file.row, file.window[1])
                - row_lead_sec(ends[file.media.id].row, file.window[1])
                for file in _synced_files(lane, other).usable
                if file.media.id in ends
            ),
            None,
        )
    return lane.apart[one, other]


def _piece_map(lane: _Lane, index: int) -> _Map:
    piece = lane.pieces[index]
    seam = index > 0 and not _continuous(lane, lane.pieces[index - 1], piece)
    return _Map(
        piece.start,
        piece.end,
        piece.lead,
        piece.src,
        1.0 / piece.scale,
        "mapped",
        seam_at=piece.start if seam else None,
        hole=None if piece.lead is not None else "no_lead_source",
    )


def _run_map(lane: _Lane, gap: int) -> _Map:
    before = lane.pieces[gap - 1] if gap > 0 else None
    after = lane.pieces[gap] if gap < len(lane.pieces) else None
    start = before.end if before is not None else -math.inf
    end = after.start if after is not None else math.inf
    if before is None:
        return _Map(start, end, None, 0.0, 0.0, "hold", hole="no_lead_clip")
    if after is not None and _continuous(lane, before, after):
        return _Map(start, end, after.lead, start - after.shift_start, 1.0, "continuity")
    if end - start > HOLD_LAST_FRAME_MAX_SEC + _EDGE:
        return _Map(start, end, None, 0.0, 0.0, "hold", hole="long_gap")
    if before.lead is None:
        return _Map(start, end, None, 0.0, 0.0, "hold", hole="no_lead_source")
    return _Map(start, end, before.lead, before.src_at(before.end) - _EDGE, 0.0, "hold")


def _map_at(lane: _Lane, t: float) -> _Map:
    index = bisect_right(lane.starts, t) - 1
    if index >= 0 and t < lane.pieces[index].end:
        return _piece_map(lane, index)
    return _run_map(lane, index + 1)


def _maps_in(lane: _Lane, lo: float, hi: float) -> list[_Map]:
    count = len(lane.pieces)
    out: list[_Map] = []
    gap = max(bisect_right(lane.starts, lo) - 1, 0)
    while True:
        run = _run_map(lane, gap)
        if run.end > lo and run.start < hi and run.end > run.start:
            out.append(run)
        if gap == count or lane.pieces[gap].start >= hi:
            return out
        if lane.pieces[gap].end > lo:
            out.append(_piece_map(lane, gap))
        gap += 1


def _synced_files(lane: _Lane, lead: str) -> _SyncedFiles:
    found = lane.files.get(lead)
    if found is None:
        found = lane.files[lead] = _line_up(lane, lead)
    return found


def _line_up(lane: _Lane, lead: str) -> _SyncedFiles:
    rows: list[CameraSync] = []
    usable: list[_SyncedFile] = []
    for media in lane.camera.media:
        row = media.sync_for(lead)
        if row is None:
            continue
        rows.append(row)
        window = lane.ranges.get(media.id)
        if not row.unsynced and window is not None:
            moved = [0.0, *accumulate(step.delta_sec for step in row.steps)]
            rate, zero = 1.0 + row.drift_ppm / 1e6, _row_pts(row, 0.0, 0.0)
            first = (window[0] - zero) / rate - max(moved) - _WIDER_SEC
            last = (window[1] - zero) / rate - min(moved) + _WIDER_SEC
            usable.append(_SyncedFile(media, row, window, tuple(_pauses(row)), first, last))
    return _SyncedFiles(tuple(rows), tuple(usable), all(row.unsynced for row in rows))


def _step_sum(row: CameraSync, lead_t: float) -> float:
    return math.fsum(step.delta_sec for step in row.steps if step.at_sec <= lead_t)


def _row_pts(row: CameraSync, lead_t: float, steps: float) -> float:
    return (lead_t + steps) * (1.0 + row.drift_ppm / 1e6) + row.offset_sec + row.lip_offset_ms / 1e3


def row_lead_sec(row: CameraSync, pts_sec: float) -> float:
    """When the lead heard what the file shows at *pts_sec*."""
    lead = (pts_sec - _row_pts(row, 0.0, 0.0)) / (1.0 + row.drift_ppm / 1e6)
    for step in row.steps:
        if lead - step.delta_sec >= step.at_sec:
            lead -= step.delta_sec
    return lead


def file_start_sec(row: CameraSync, source: SourceRecording | None) -> float:
    """The second of its recording at which *row* has the file start, as a typed offset."""
    video = source.video if source is not None else None
    return (video.start_pts_sec if video is not None else 0.0) - row.offset_sec


def on_moved_clock(row: CameraSync, moved_sec: float) -> CameraSync:
    """*row* for the same recording whose file counts from *moved_sec* later than it did.

    A tool that writes a file again can set its clock back to 0.
    """
    return row.model_copy(update={"offset_sec": row.offset_sec + moved_sec})


def steps_later(row: CameraSync, later_sec: float) -> tuple[float, list[SyncStep]]:
    """The steps of *row* on a lead's clock that reads *later_sec* more, and what those from
    before it starts add to the row's offset."""
    added, steps = 0.0, []
    for step in row.steps:
        at = step.at_sec + later_sec
        if at > 0.0:
            steps.append(step.model_copy(update={"at_sec": at}))
        else:
            added += step.delta_sec * (1.0 + row.drift_ppm * 1e-6)
    return added, steps


def on_other_lead(
    row: CameraSync, lead_source_id: str, later_sec: float, row_id: str
) -> CameraSync:
    """*row* for another recording of the same clock, which reads *later_sec* more."""
    added, steps = steps_later(row, later_sec)
    offset = row.offset_sec - later_sec * (1.0 + row.drift_ppm * 1e-6) + added
    return row.model_copy(
        update={
            "id": row_id,
            "lead_source_id": lead_source_id,
            "offset_sec": offset,
            "steps": steps,
        }
    )


def _pauses(row: CameraSync) -> list[tuple[float, float]]:
    """When the camera was paused, by the lead's clock: it goes on earlier in its file after it.

    A shorter one is held or a few lost frames, and no reason to show another camera.
    """
    return [
        (step.at_sec + step.delta_sec, step.at_sec)
        for step in row.steps
        if -step.delta_sec > HOLD_LAST_FRAME_MAX_SEC
    ]


def _pick(lane: _Lane, lead: str, lead_t: float) -> _Pick | HoleReason:
    if not lane.camera.media:
        return "outside_media"
    files = _synced_files(lane, lead)
    if files.unsynced:
        return "unsynced"
    for file in files.usable:
        if not file.first <= lead_t <= file.last:
            continue
        if any(start <= lead_t < end for start, end in file.pauses):
            continue
        steps = _step_sum(file.row, lead_t)
        pts = _row_pts(file.row, lead_t, steps)
        if file.window[0] <= pts < file.window[1]:
            return _Pick(file.media, file.row, steps, pts)
    return "outside_media"


def _frame(lane: _Lane, m: _Map, t: float) -> CameraFrame | Hole:
    camera_id = lane.camera.id
    if m.hole is not None or m.lead is None:
        return Hole(camera_id, m.hole or "no_lead_source")
    picked = _pick(lane, m.lead, m.lead_at(t))
    if isinstance(picked, str):
        return Hole(camera_id, picked)
    seam = m.seam_at is not None and abs(t - m.seam_at) <= _EDGE
    return CameraFrame(camera_id, picked.media.id, picked.pts, m.lead, m.how, seam)


def _breaks(lane: _Lane, m: _Map, lo: float, hi: float) -> list[float]:
    points = {lo, hi}
    if m.lead is None or m.rate == 0.0:
        return sorted(points)
    files = _synced_files(lane, m.lead)
    span = (m.lead_at(lo), m.lead_at(hi))
    for row in files.rows:
        for at in (*(step.at_sec for step in row.steps), *(start for start, _ in _pauses(row))):
            if span[0] < at < span[1]:
                points.add(m.start + (at - m.src) / m.rate)
    pieces = sorted(points)
    for left, right in pairwise(pieces):
        begin, mid, end = (m.lead_at(at) for at in (left, (left + right) / 2.0, right))
        for file in files.usable:
            if file.last < begin or file.first > end:
                continue
            row = file.row
            slope = m.rate * (1.0 + row.drift_ppm / 1e6)
            base = _row_pts(row, begin, _step_sum(row, mid))
            for bound in file.window:
                cross = left + (bound - base) / slope if slope else None
                if cross is not None and left < cross < right:
                    points.add(cross)
    return sorted(points)


def _map_spans(lane: _Lane, m: _Map, lo: float, hi: float) -> list[CameraSpan | HoleSpan]:
    camera_id = lane.camera.id
    if m.hole is not None or m.lead is None:
        return [HoleSpan(lo, hi, Hole(camera_id, m.hole or "no_lead_source"))]
    out: list[CameraSpan | HoleSpan] = []
    for left, right in pairwise(_breaks(lane, m, lo, hi)):
        mid = m.lead_at((left + right) / 2.0)
        picked = _pick(lane, m.lead, mid)
        if isinstance(picked, str):
            out.append(HoleSpan(left, right, Hole(camera_id, picked)))
            continue
        row = picked.row
        seam = m.seam_at if m.seam_at is not None and abs(left - m.seam_at) <= _EDGE else None
        out.append(
            CameraSpan(
                left,
                right,
                picked.media.id,
                _row_pts(row, m.lead_at(left), picked.steps),
                m.rate * (1.0 + row.drift_ppm / 1e6),
                m.how,
                seam,
                camera_id,
                m.lead,
            )
        )
    return out


def _lane_spans(lane: _Lane, start: float, end: float) -> list[CameraSpan | HoleSpan]:
    spans: list[CameraSpan | HoleSpan] = []
    for m in _maps_in(lane, start, end):
        spans.extend(_map_spans(lane, m, max(m.start, start), min(m.end, end)))
    return _coalesce(spans)


def _held(lane: _Lane, t: float) -> CameraSpan | None:
    """The last picture before the hole at *t*, if the hole is short enough to hold it."""
    reach = HOLD_LAST_FRAME_MAX_SEC + _WIDER_SEC
    before: CameraSpan | None = None
    #: Where the last picture ended that wasn't held itself, as over a short hole in the sound.
    since = t - reach
    for span in _lane_spans(lane, t - reach, t + reach):
        # Where a file ends right at a cut, rounding can leave a picture of no length.
        if isinstance(span, HoleSpan) or span.timeline_end - span.timeline_start <= _EDGE:
            continue
        if span.timeline_end <= t + _EDGE:
            before = span
            if span.how != "hold":
                since = span.timeline_end
            continue
        if before is None or span.timeline_start - since > HOLD_LAST_FRAME_MAX_SEC + _EDGE:
            return None
        start, end = before.timeline_end, span.timeline_start
        last = before.pts_start if before.how == "hold" else before.pts_at(start) - _EDGE
        return replace(
            before,
            timeline_start=start,
            timeline_end=end,
            pts_start=last,
            scale=0.0,
            how="hold",
            seam_at=None,
        )
    return None


def _joins(before: CameraSpan | HoleSpan, after: CameraSpan | HoleSpan) -> bool:
    if isinstance(before, HoleSpan) and isinstance(after, HoleSpan):
        return before.hole == after.hole
    if not (isinstance(before, CameraSpan) and isinstance(after, CameraSpan)):
        return False
    return (
        after.seam_at is None
        and before.media_id == after.media_id
        and before.how == after.how
        and before.lead_source_id == after.lead_source_id
        and abs(before.scale - after.scale) <= 1e-12
        and abs(before.pts_at(after.timeline_start) - after.pts_start) <= _EDGE
    )


def _coalesce(spans: Iterable[CameraSpan | HoleSpan]) -> list[CameraSpan | HoleSpan]:
    out: list[CameraSpan | HoleSpan] = []
    for span in spans:
        if out and out[-1].timeline_end == span.timeline_start and _joins(out[-1], span):
            out[-1] = replace(out[-1], timeline_end=span.timeline_end)
        else:
            out.append(span)
    return out


def _shot_at(shots: Iterable[Shot], t: float) -> Shot | None:
    return next((s for s in shots if s.start - _EDGE <= t < s.end - _EDGE), None)


def _add_picture(spans: list[PictureSpan], start: float, end: float, picture: Picture) -> None:
    """Add *picture* to *spans*, or make the last of them longer if it goes on."""
    piece = PictureSpan(start, end, picture.kind, picture.camera_id, picture.also)
    if spans and spans[-1].end == start and replace(spans[-1], start=start, end=end) == piece:
        spans[-1] = replace(spans[-1], end=end)
    else:
        spans.append(piece)


def _usable(frame: CameraFrame | Hole, *, allow_hold: bool) -> CameraFrame | None:
    if isinstance(frame, Hole):
        return None
    return frame if allow_hold or frame.how != "hold" else None


class CameraFrameMixin:
    _project: EpisodeProject
    _frozen: bool

    def followed_clip_spans(self, track_id: str) -> Sequence[TimelineClipSpan]:
        raise NotImplementedError

    def _camera_lane(self, camera: Camera | str) -> _Lane:
        cam = _camera_of(self._project, camera)
        if not self._frozen:
            return _build_lane(self._project, cam, self.followed_clip_spans(cam.follows_track_id))
        lanes: dict[str, _Lane] = self.__dict__.setdefault("_camera_lanes", {})
        if cam.id not in lanes:
            spans = self.followed_clip_spans(cam.follows_track_id)
            lanes[cam.id] = _build_lane(self._project, cam, spans)
        return lanes[cam.id]

    def camera_frame_at(self, camera: Camera | str, t: float) -> CameraFrame | Hole:
        lane = self._camera_lane(camera)
        found = _frame(lane, _map_at(lane, t), t)
        held = _held(lane, t) if isinstance(found, Hole) else None
        if held is None:
            return found
        return CameraFrame(
            held.camera_id, held.media_id, held.pts_start, held.lead_source_id, held.how
        )

    def camera_spans(
        self, camera: Camera | str, start: float, end: float
    ) -> list[CameraSpan | HoleSpan]:
        """Where *camera* has which picture. One that is away for a moment holds its last frame."""
        lane = self._camera_lane(camera)
        spans = _lane_spans(lane, start, end)
        for index, span in enumerate(spans):
            lo, hi = span.timeline_start, span.timeline_end
            if isinstance(span, HoleSpan) and hi - lo <= HOLD_LAST_FRAME_MAX_SEC + _EDGE:
                held = _held(lane, (lo + hi) / 2.0)
                if held is not None:
                    spans[index] = replace(held, timeline_start=lo, timeline_end=hi)
        return _coalesce(spans)

    def eligible_cameras(self, t: float) -> list[str]:
        return [
            cam.id
            for cam in self._project.timeline.cameras
            if _usable(self.camera_frame_at(cam, t), allow_hold=False) is not None
        ]

    def picture_at(self, t: float) -> Picture:
        shots = sorted(self._project.timeline.program.shots, key=lambda s: s.start)
        return self._picture_at(t, shots, _shot_at(shots, t))

    def _picture_at(self, t: float, shots: Sequence[Shot], current: Shot | None) -> Picture:
        """*shots* is sorted by start and *current* is the one playing at *t*.

        A grid closes up to those of its cameras that have a picture.
        """
        known = {cam.id: cam for cam in self._project.timeline.cameras}
        chosen = () if current is None else dict.fromkeys((current.cam, *current.also))
        found = [self.camera_frame_at(known[cam_id], t) for cam_id in chosen if cam_id in known]
        shown = [frame for frame in found if isinstance(frame, CameraFrame)]
        if shown:
            first, *others = shown
            return Picture(
                "hold" if first.how == "hold" else "frame",
                first.camera_id,
                first,
                tuple(frame.camera_id for frame in others),
            )
        order = self._angle_order(current, shots, t)
        for allow_hold in (False, True):
            for cam_id in order:
                frame = _usable(self.camera_frame_at(cam_id, t), allow_hold=allow_hold)
                if frame is not None:
                    kind: PictureKind = "frame" if current is None else "angle"
                    if frame.how == "hold":
                        kind = "hold"
                    return Picture(kind, cam_id, frame)
        return Picture("no_camera", None, None)

    def _angle_order(self, current: Shot | None, shots: Sequence[Shot], t: float) -> list[str]:
        """The cameras to look for a picture in at *t*, the first one first.

        A shot that someone chose doesn't go by the shots after it: a live switch replaces those
        as it goes on, and shows the same before it is saved.
        """
        cameras = self._project.timeline.cameras
        left = {c.id for c in cameras}
        chosen = current is not None and current.source == "pinned"
        after = len(shots) if chosen else bisect_right(shots, t + _EDGE, key=lambda s: s.start)
        coming = islice(shots, after, None)
        order: list[str] = []
        for cam in chain(
            () if current is None else (current.cam,),
            (s.cam for s in coming if s is not current),
            (c.id for c in cameras if c.wide),
            (c.id for c in cameras),
        ):
            if not left:  # a long show has thousands of shots, and a few cameras
                break
            if cam in left:
                left.remove(cam)
                order.append(cam)
        return order

    def _picture_edges(self, shots: Sequence[Shot], start: float, end: float) -> list[float]:
        """Every time in between at which the picture can become another one."""
        points = {start, end}
        for cam in self._project.timeline.cameras:
            for edge in self.camera_spans(cam, start, end):
                points.update((edge.timeline_start, edge.timeline_end))
        points.update(p for s in shots for p in (s.start, s.end) if start < p < end)
        return sorted(points)

    def picture_spans(self, start: float, end: float) -> list[PictureSpan]:
        shots = sorted(self._project.timeline.program.shots, key=lambda s: s.start)
        out: list[PictureSpan] = []
        ended = 0
        for lo, hi in pairwise(self._picture_edges(shots, start, end)):
            mid = (lo + hi) / 2.0
            while ended < len(shots) and shots[ended].end - _EDGE <= mid:
                ended += 1
            current = _shot_at(islice(shots, ended, None), mid)
            picture = self._picture_at(mid, shots, current)
            _add_picture(out, lo, hi, picture)
        return out

    def stand_in_spans(self, start: float, end: float) -> list[PictureSpan]:
        """Where some synced camera has no picture: what a pinned shot without one shows there."""
        cameras = [
            cam for cam in self._project.timeline.cameras if camera_syncs(self._project, cam)
        ]
        out: list[PictureSpan] = []
        for lo, hi in pairwise(self._picture_edges((), start, end)):
            mid = (lo + hi) / 2.0
            if any(isinstance(self.camera_frame_at(cam, mid), Hole) for cam in cameras):
                _add_picture(out, lo, hi, self._picture_at(mid, (), None))
        return out

    def no_camera_spans(self, start: float, end: float) -> list[tuple[float, float]]:
        return [(s.start, s.end) for s in self.picture_spans(start, end) if s.kind == "no_camera"]
