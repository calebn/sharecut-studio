"""Where a recording session's seconds are after the edits made since it landed.

A guest's file can finish uploading days after the host cut the session. Its place in the
session is known to the millisecond, so nothing is measured: what happened to the others since
they landed is done to the late file too.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_replay import (
    EPS,
    ZERO,
    Bench,
    Cut,
    Seams,
    lag_behind,
    log_seams,
    place_on,
    share_at,
)
from podcast_mcp.edits.record_placement import ClipSpan
from podcast_mcp.engines.clips_ops import slice_timeline_range_from_clips
from podcast_mcp.models import Clip, EpisodeProject, ReinsertClips

Recorded = Mapping[str, Sequence[ClipSpan]]
"""Per source of the session, where it landed or would have before any edit."""

_AGREES = 0.9
"""How much of a person's audio has to play where the replayed edits put it."""

_TOGETHER_SEC = 0.5
"""How far Line up may have moved the people of a session against each other."""


@dataclass(frozen=True)
class FollowedTake:
    """A late file's clips after the edits, and what each cut took of it."""

    clips: list[Clip]
    seams: dict[str, Seams]
    own_edges: frozenset[float]
    """Where the file starts, stops or paused: edges that no cut made."""


_INSIDE = 2 * EPS
"""How far before the end of a piece it is looked up: at its end a cut may begin."""


class Opened(NamedTuple):
    """Time put in, like an ad: everything from *at* on plays *sec* later."""

    at: float
    sec: float


@dataclass(frozen=True)
class SessionEdits:
    """The edits since the session landed: a shift, then the steps in order, on its clock."""

    lead: float
    steps: list[Cut | Opened]
    """A cut without a record is one that the edit log doesn't have, like a trimmed head."""

    in_quiet: frozenset[tuple[str, str]]
    """The sides (``pre``, ``post``) of a cut that lay in time put in: no clip meets it there."""

    def places(
        self, project: EpisodeProject, secs: Sequence[float], *, defaults: EffectiveConfig
    ) -> list[float | None]:
        """Where these seconds of the session play now, or else the first after each that does."""
        whole = [ClipSpan(0.0, max(secs, default=0.0) + ZERO, 0.0)]
        clips = self.follow(project, "", "", whole, defaults=defaults).clips
        return [
            next(
                (
                    clip.timeline_start + max(0.0, sec - clip.source_start)
                    for clip in clips
                    if clip.source_end > sec + EPS
                ),
                None,
            )
            for sec in secs
        ]

    def follow(
        self,
        project: EpisodeProject,
        track_id: str,
        source_id: str,
        spans: Sequence[ClipSpan],
        *,
        defaults: EffectiveConfig,
    ) -> FollowedTake:
        own_edges = frozenset(edge for span in spans for edge in span[:2])
        lane = [
            Clip(
                id=f"{source_id}-{index}",
                track_id=track_id,
                source_id=source_id,
                source_start=span.source_start,
                source_end=span.source_end,
                timeline_start=span.timeline_start + ZERO,
            )
            for index, span in enumerate(spans)
        ]
        if not self.steps and not self.lead:
            at_zero = [span.timeline_start for span in spans]
            return FollowedTake(_moved(lane, at_zero), {}, own_edges)
        begins = ZERO - self.lead
        if any(clip.timeline_start < begins for clip in lane):  # Before the episode does.
            end = max(begins, *(clip.timeline_end for clip in lane))
            lane = slice_timeline_range_from_clips(lane, begins, end, defaults=defaults)
            lane = _moved(lane, [clip.timeline_start + begins for clip in lane])
        if not lane:
            return FollowedTake([], {}, own_edges)
        bench = Bench(project, lane, defaults)
        seams = {}
        for step in self.steps:
            if isinstance(step, Cut):
                made = bench.make(step)
                if not step.record_id:
                    continue
                seams[step.record_id] = _apart(
                    made,
                    *(side for side in ("pre", "post") if (step.record_id, side) in self.in_quiet),
                )
            else:
                bench.open(*step)
        # Rounded, or the first one may start a hair before 0.
        starts = [round(clip.timeline_start - begins, 9) + 0.0 for clip in bench.clips]
        return FollowedTake(_moved(bench.clips, starts), seams, own_edges)


def _moved(clips: Sequence[Clip], starts: Sequence[float]) -> list[Clip]:
    return [
        clip.model_copy(update={"timeline_start": start})
        for clip, start in zip(clips, starts, strict=True)
    ]


def edits_since(
    project: EpisodeProject,
    recorded: Recorded,
    people: Sequence[Sequence[str]],
    *,
    defaults: EffectiveConfig,
) -> SessionEdits | None:
    """What was done to a session since it landed, or None when that can't be told.

    ``people`` are each person's source ids, the one to go by first. Someone whose clock was
    corrected is no measure. Someone who doesn't show where all the others play goes after the
    rest, like a guest who had stopped before an ad. Then comes who knows most of the cuts, and
    then whose place takes the fewest steps that the log doesn't have.
    Clips that were moved about, or people who were moved apart, give None: then no place is in
    step with everybody.
    """
    lanes = {
        index: lane
        for index, ids in enumerate(people)
        if (lane := _as_recorded(project, recorded, ids))
    }
    found: list[tuple[bool, int, int, SessionEdits]] = []
    for index, lane in lanes.items():
        if any(clip.timing is not None for clip in lane):
            continue
        replay = _Replay(project, recorded, people[index], list(lanes.values()), lane, defaults)
        rest = [source_id for ids in people if ids is not people[index] for source_id in ids]
        replay.log(rest)
        if not replay.settle():
            continue
        mine = _without_copies(lane, replay.now)
        lag, share = lag_behind(mine, replay.now)
        lead = lag + ZERO if abs(lag + ZERO) > EPS else 0.0
        others = [_without_copies(o, replay.now) for i, o in lanes.items() if i != index]
        if any(clip.source_start < -lead - EPS for each in (mine, *others) for clip in each):
            continue  # The start would go, and somebody still plays it.
        shares = [share_at(lag, other, replay.now, within=_TOGETHER_SEC) for other in others]
        if all(each >= _AGREES for each in (share, *shares)):
            edits = SessionEdits(lead, replay.steps, frozenset(replay.in_quiet))
            missed = any(
                not share_at(lag, [clip], replay.now, within=_TOGETHER_SEC)
                for other in others
                for clip in other
            )
            found.append((missed, replay.borrowed, bool(lead) + replay.unlogged, edits))
    return min(found, key=lambda each: each[:3])[3] if found else None


def keep_followed(
    project: EpisodeProject, track_id: str, clips: Sequence[Clip], take: FollowedTake
) -> None:
    """Give the placed *clips* the fades of their cuts, and tell the edit log about them."""
    for clip, piece in zip(clips, take.clips, strict=True):
        if piece.source_start not in take.own_edges:
            clip.fade_in_ms, clip.join_in_mode = piece.fade_in_ms, piece.join_in_mode
        if piece.source_end not in take.own_edges:
            clip.fade_out_ms = piece.fade_out_ms
    track = project.track_by_id(track_id)
    if track is not None:  # Without a clip, a lane plays its whole file unless it says so.
        track.timeline_empty = not any(clip.track_id == track_id for clip in project.clips)
    log_seams(project, track_id, take.seams)


def _apart(made: Seams, *sides: str) -> Seams:
    """*made* without what it says of the clips on those sides of the cut."""
    seams, edges = made
    gone = {"pre": "out", "post": "in"}
    out = [seam.model_copy(update=dict.fromkeys(sides)) for seam in seams]
    return out, [edge for edge in edges if edge.side not in {gone[side] for side in sides}]


def _recorded_at(recorded: Recorded, source_id: str | None, sec: float) -> float | None:
    for span in recorded.get(source_id or "", ()):
        if span.source_start - EPS <= sec <= span.source_end + EPS:
            return sec + span.timeline_start - span.source_start
    return None


def _as_recorded(
    project: EpisodeProject, recorded: Recorded, source_ids: Sequence[str]
) -> list[Clip]:
    """One person's clips in timeline order, their source seconds turned into session seconds."""
    out = []
    for clip in project.clips:
        if clip.source_id not in source_ids:
            continue
        middle = (clip.source_start + clip.source_end) / 2
        if (at := _recorded_at(recorded, clip.source_id, middle)) is None:
            continue
        ends = {
            "source_start": clip.source_start + at - middle,
            "source_end": clip.source_end + at - middle,
        }
        out.append(clip.model_copy(update=ends))
    return sorted(out, key=lambda clip: clip.timeline_start)


class _Piece(NamedTuple):
    """A clip of the reference: where it was on the clock after the log's cuts, and is now."""

    start: float
    end: float
    lag: float


def _pieces(lane: Sequence[Clip], clock: Sequence[Clip]) -> list[tuple[Clip, _Piece]]:
    out = []
    for clip in lane:
        if (at := place_on(clock, clip.source_start)) is not None:
            length = clip.source_end - clip.source_start
            out.append((clip, _Piece(at, at + length, clip.timeline_start + ZERO - at)))
    return out


def _in_order(pieces: Sequence[_Piece]) -> list[int]:
    """The most of *pieces*, which are in timeline order, that is still in recorded order."""
    if all(a.end <= b.start + EPS for a, b in pairwise(pieces)):
        return list(range(len(pieces)))
    best: list[tuple[float, int | None]] = []
    for index, piece in enumerate(pieces):
        length = piece.end - piece.start
        ahead = [(best[i][0], i) for i in range(index) if pieces[i].end <= piece.start + EPS]
        weight, before = max(ahead, default=(0.0, None))
        best.append((weight + length, before))
    kept: list[int] = []
    at: int | None = max(range(len(best)), key=lambda i: best[i][0])
    while at is not None:
        kept.append(at)
        at = best[at][1]
    return kept[::-1]


def _ordered(pieces: Sequence[tuple[Clip, _Piece]]) -> list[tuple[Clip, _Piece]]:
    return [pieces[i] for i in _in_order([piece for _clip, piece in pieces])]


def _without_copies(lane: Sequence[Clip], clock: Sequence[Clip]) -> list[Clip]:
    """*lane* without passages that play a second time, like a teaser."""
    pieces = _pieces(lane, clock)
    kept = _ordered(pieces)
    first = {id(clip) for clip, _piece in kept}
    copies = {
        id(clip)
        for clip, piece in pieces
        if id(clip) not in first
        and sum(_overlap(piece, other) for _clip, other in kept) > (piece.end - piece.start) / 2
    }
    return [clip for clip in lane if id(clip) not in copies]


def _overlap(a: _Piece, b: _Piece) -> float:
    return max(0.0, min(a.end, b.end) - max(a.start, b.start))


class _Point(NamedTuple):
    """A second of a cut, and where on the clock that was when it was made."""

    after: float
    at: float


class _Replay:
    """The edits made again on a clock and on one person's recording as it landed."""

    def __init__(
        self,
        project: EpisodeProject,
        recorded: Recorded,
        source_ids: Sequence[str],
        lanes: Sequence[Sequence[Clip]],
        lane: Sequence[Clip],
        defaults: EffectiveConfig,
    ) -> None:
        self.steps: list[Cut | Opened] = []
        self.in_quiet: set[tuple[str, str]] = set()
        self._project = project
        self._recorded = recorded
        self._own = source_ids
        self._plays = lane
        self._lanes = lanes
        self.unlogged = 0
        self.borrowed = 0
        self._shift = 0.0
        self._clock = Bench.clock(project, defaults)
        self._originals = [
            clip for each in lanes for clip, _piece in _ordered(_pieces(each, self.now))
        ]
        landed = [
            Clip(
                id=f"{source_id}-{index}",
                track_id="landed",
                source_start=span.timeline_start,
                source_end=span.timeline_start + span.duration_s,
                timeline_start=span.timeline_start + ZERO,
            )
            for source_id in source_ids
            for index, span in enumerate(recorded.get(source_id, ()))
        ]
        self._landed = Bench(project, landed, defaults)

    @property
    def now(self) -> list[Clip]:
        return self._clock.clips

    def log(self, others: Sequence[str]) -> None:
        """Make the edit log's cuts.

        Each is found by what it took of this person, or else of one of the *others*. A cut
        that names nobody was made beside the session, or before it was there, and one that
        names only a copy was made on that. If it moved the session, it moved all of it.
        """
        cuts = [
            (record, record.inverse)
            for record in self._project.editorial.edit_log
            if isinstance(record.inverse, ReinsertClips)
        ]
        for index, (record, inverse) in enumerate(cuts):
            if points := self._points(inverse, self._own):
                later = [clip for _r, cut in cuts[index + 1 :] for clip in self._took(cut)]
                start = self._make_room(record.id, points, inverse.duration_sec, later)
            elif points := self._points(inverse, others):
                start = points[0].at - points[0].after
                self.borrowed += 1
            else:
                self._beside(record.timeline_start, inverse)
                continue
            self._do(Cut(record.id, start, inverse.duration_sec, inverse.pad))

    def _beside(self, start: float | None, inverse: ReinsertClips) -> None:
        """Note how far a cut outside the session moved it: not at all when it came after."""
        if start is not None and start < self._begins() - ZERO + self._shift:
            self._shift -= inverse.duration_sec - (inverse.pad.sec if inverse.pad else 0.0)

    def _begins(self) -> float:
        return min((clip.timeline_start for clip in self._landed.clips), default=float("inf"))

    def _took(self, inverse: ReinsertClips) -> list[tuple[float, float]]:
        """The session seconds that a cut took of this person."""
        took = []
        for clip in (clip for seam in inverse.tracks for clip in seam.removed):
            if clip.source_id in self._own:
                start = _recorded_at(self._recorded, clip.source_id, clip.source_start)
                if start is not None:
                    took.append((start, start + clip.source_end - clip.source_start))
        return took

    def _still_plays(self, clip: Clip) -> bool:
        """Whether a cut took *clip* from a copy: it plays on, all or a part of it."""
        start = _recorded_at(self._recorded, clip.source_id, clip.source_start)
        end = _recorded_at(self._recorded, clip.source_id, clip.source_end)
        if start is None or end is None:
            return False
        return any(
            whole.source_id == clip.source_id
            and min(whole.source_end, end) - max(whole.source_start, start) > EPS
            for whole in self._originals
        )

    def settle(self) -> bool:
        """Do what the log doesn't have, read from where the person plays now.

        Later than the piece before is time put in, like an ad. Earlier is a passage closed by a
        trim. False when what would go still plays, so it was moved.
        """
        pieces = [piece for _clip, piece in _pieces(self._plays, self.now)]
        order = _in_order(pieces)
        steps: list[Cut | Opened] = []
        if head := self._trimmed_head(pieces[order[0]] if order else None):
            steps.append(head)
        kept: list[_Piece] = []
        for index in order:
            piece = pieces[index]
            back = next((i for i, p in enumerate(kept) if abs(p.lag - piece.lag) <= EPS), None)
            if back is not None:  # What is between was only nudged.
                while len(kept) > back + 1 and abs(kept[-1].lag - piece.lag) > EPS:
                    kept.pop()
            kept.append(piece)
        for before, piece in pairwise(kept):
            change = piece.lag - before.lag
            if change > EPS:
                steps.append(Opened(piece.start, change))
            elif change < -EPS:
                steps.append(self._closed(before.end, piece.start, -change))
        everybody = [piece for lane in self._lanes for _clip, piece in _pieces(lane, self.now)]
        for step in reversed(steps):
            if isinstance(step, Cut):
                gone = _Piece(step.start, step.start + step.duration, 0.0)
                if any(_overlap(gone, piece) > EPS for piece in everybody):
                    return False
            self._do(step)
            self.unlogged += 1
        return True

    def _trimmed_head(self, first: _Piece | None) -> Cut | None:
        """A trim of the session's start that moved the rest up to where it began."""
        if first is None:
            return None
        begins = self._begins()
        trimmed = min(self._shift - first.lag, first.start - begins)
        if trimmed <= EPS:
            return None
        return self._closed(begins, first.start, trimmed)

    def _closed(self, after: float, until: float, sec: float) -> Cut:
        """A cut without a record of *sec*, from the first that this person lost in between."""
        for clip in self._landed.clips:
            start = max(clip.timeline_start, after)
            if min(clip.timeline_end, until) - start > EPS:
                return Cut("", min(start, until - sec), sec, None)
        return Cut("", until - sec, sec, None)

    def _do(self, step: Cut | Opened) -> None:
        for bench in (self._clock, self._landed):
            if isinstance(step, Cut):
                bench.make(step)
            else:
                bench.open(*step)
        self.steps.append(step)

    def _points(self, inverse: ReinsertClips, source_ids: Sequence[str]) -> list[_Point]:
        """What the cut says of these sources: a second of it, and where that was."""
        found = []
        for seam in inverse.tracks:
            removed = [clip for clip in seam.removed if not self._still_plays(clip)]
            seconds = []
            if len(removed) == len(seam.removed):  # Beside a copy, the edges can be a copy's too.
                if seam.pre is not None:
                    seconds.append((seam.pre.source_id, seam.pre.sec, 0.0, -_INSIDE))
                if seam.post is not None:
                    end = inverse.duration_sec
                    seconds.append((seam.post.source_id, seam.post.sec, end, 0.0))
            for clip in removed:
                seconds.append((clip.source_id, clip.source_start, clip.timeline_start, 0.0))
                seconds.append((clip.source_id, clip.source_end, clip.timeline_end, -_INSIDE))
            for source_id, sec, after, side in seconds:
                if source_id not in source_ids:
                    continue
                session_sec = _recorded_at(self._recorded, source_id, sec)
                if session_sec is None:
                    continue
                at = place_on(self.now, session_sec + side)
                if at is not None:
                    found.append(_Point(after, at - side))
        found.sort()
        if any(b.at < a.at - EPS for a, b in pairwise(found)):  # It ran from a copy into the rest.
            return []
        return found

    def _make_room(
        self,
        record_id: str,
        points: Sequence[_Point],
        duration: float,
        later: Sequence[tuple[float, float]],
    ) -> float:
        """Where the cut starts, with the time inside it that was put in before it was made.

        ``later`` is what the cuts after it took of the person: it was still there.
        """
        after, at = points[0]
        if not self._was_there(at - after, at, later):  # Silenced by hand, so nothing was put in.
            points = [_Point(0.0, at - after), *points]
        after, at = points[0]
        quiet = min(after, self._quiet(at, before=True))
        start, moved = at - quiet, 0.0
        for point in (*points, None):
            if point is not None:
                missing = point.after - (point.at + moved - start)
                at = point.at + moved
            else:
                left = duration - points[-1].after
                missing = left - min(left, self._quiet(at, before=False))
                if not self._was_there(at, at + left, later):
                    missing = 0.0
            if missing < -EPS:  # A trim had closed up a part of it.
                self._do(Cut("", at + missing, -missing, None))
                self.unlogged += 1
                moved += missing
            elif missing > EPS:
                if point is points[0]:
                    self.in_quiet.add((record_id, "pre"))
                elif point is None:
                    self.in_quiet.add((record_id, "post"))
                self._do(Opened(at, missing))
                moved += missing
        return start

    def _was_there(self, start: float, end: float, later: Sequence[tuple[float, float]]) -> bool:
        """Whether something from there on the clock plays now, or was cut later."""
        there = [(clip.source_start, clip.source_end) for clip in self._plays]
        for clip in self.now:
            shift = clip.timeline_start - clip.source_start
            first = max(start - shift, clip.source_start)
            last = min(end - shift, clip.source_end)
            if last - first > EPS and any(
                min(last, b) - max(first, a) > EPS for a, b in (*there, *later)
            ):
                return True
        return False

    def _quiet(self, at: float, *, before: bool) -> float:
        """How long nothing of the person plays right before or after *at*."""
        if before:
            ends = [
                min(c.timeline_end, at) for c in self._landed.clips if c.timeline_start < at - EPS
            ]
            return at - max(ends, default=float("-inf"))
        starts = [
            max(c.timeline_start, at) for c in self._landed.clips if c.timeline_end > at + EPS
        ]
        return min(starts, default=float("inf")) - at
