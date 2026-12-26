"""Where a recording session's seconds are after the edits made since it landed.

A guest's file can finish uploading days after the host cut the session. Its place in the
session is known to the millisecond, so nothing is measured: what happened to the others since
they landed is done to the late file too.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import chain, pairwise
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_clock import (
    EPS,
    ZERO,
    Clock,
    Cut,
    Stretch,
    in_order,
    lag_behind,
    share_at,
)
from podcast_mcp.edits.cut_replay import Bench, Seams, log_seams
from podcast_mcp.edits.record_placement import ClipSpan
from podcast_mcp.engines.clips_ops import slice_timeline_range_from_clips
from podcast_mcp.models import Clip, EpisodeProject, ReinsertClips
from podcast_mcp.util.intervals import HalfOpenIntervalIndex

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
    """Time put in at ``at``, or as early as ``since``: nobody who landed plays in between."""

    since: float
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

    def places(self, secs: Sequence[float]) -> list[float | None]:
        """Where these seconds of the session play now, or else the first after each that does."""
        begins = ZERO - self.lead
        clock = Clock([Stretch(max(0.0, -self.lead), max(secs, default=0.0) + ZERO, ZERO)])
        for step in self.steps:
            clock.make(step) if isinstance(step, Cut) else clock.open(step.at, step.sec)
        return [
            next((max(s.begins, sec + s.shift) - begins for s in clock if s.last > sec + EPS), None)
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
            else:  # Someone can begin the next take a hair before the others.
                early = [
                    clip.timeline_start
                    for clip in bench.clips
                    if step.since - EPS <= clip.timeline_start < step.at < clip.timeline_end
                ]
                bench.open(min(early, default=step.at), step.sec)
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
        replay = _Replay(project, recorded, people[index], list(lanes.values()), lane)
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


def _pieces(lane: Sequence[Clip], clock: Clock) -> list[tuple[Clip, _Piece]]:
    out = []
    for clip in lane:
        if (at := clock.place(clip.source_start)) is not None:
            length = clip.source_end - clip.source_start
            out.append((clip, _Piece(at, at + length, clip.timeline_start + ZERO - at)))
    return out


def _ordered(pieces: Sequence[tuple[Clip, _Piece]]) -> list[tuple[Clip, _Piece]]:
    return [pieces[i] for i in in_order([(piece.start, piece.end) for _clip, piece in pieces])]


def _without_copies(lane: Sequence[Clip], clock: Clock) -> list[Clip]:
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


def _opened(before: _Piece, after: _Piece, everybody: Sequence[_Piece]) -> Opened:
    """The time put in between two pieces of one person, by what all who landed play there."""
    halfway = (before.lag + after.lag) / 2
    there = [piece for piece in everybody if piece.start < after.start]
    since = max([before.end, *(min(p.end, after.start) for p in there if p.lag < halfway)])
    at = min([after.start, *(p.start for p in there if p.lag > halfway and p.start >= since)])
    # Longer than people start apart, and somebody had left: a late guest may talk in there.
    return Opened(max(since, at - _TOGETHER_SEC), at, after.lag - before.lag)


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
    ) -> None:
        self.steps: list[Cut | Opened] = []
        self.in_quiet: set[tuple[str, str]] = set()
        self._project = project
        self._recorded = recorded
        self._own = source_ids
        self._plays = lane
        self._there = [(clip.source_start, clip.source_end) for clip in lane]
        self._lanes = lanes
        self.unlogged = 0
        self.borrowed = 0
        self._shift = 0.0
        self.now = Clock()
        originals: defaultdict[str | None, list[tuple[float, float]]] = defaultdict(list)
        for clip, _piece in (pair for each in lanes for pair in _ordered(_pieces(each, self.now))):
            originals[clip.source_id].append((clip.source_start, clip.source_end))
        self._originals = {
            source_id: HalfOpenIntervalIndex.build(spans) for source_id, spans in originals.items()
        }
        self._landed = Clock(
            Stretch(span.timeline_start, span.timeline_start + span.duration_s, ZERO)
            for source_id in source_ids
            for span in recorded.get(source_id, ())
        )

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
        took = [self._took(cut) for _record, cut in cuts]
        for index, (record, inverse) in enumerate(cuts):
            if points := self._points(inverse, self._own):
                later = list(chain.from_iterable(took[index + 1 :]))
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
        return min((stretch.begins for stretch in self._landed), default=float("inf"))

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
        play = self._originals.get(clip.source_id)
        return play is not None and play.overlaps(start + EPS, end - EPS)

    def settle(self) -> bool:
        """Do what the log doesn't have, read from where the person plays now.

        Later than the piece before is time put in, like an ad. Earlier is a passage closed by a
        trim. False when what would go still plays, so it was moved.
        """
        pieces = [piece for _clip, piece in _pieces(self._plays, self.now)]
        order = in_order([(piece.start, piece.end) for piece in pieces])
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
        everybody = [piece for lane in self._lanes for _clip, piece in _pieces(lane, self.now)]
        for before, piece in pairwise(kept):
            change = piece.lag - before.lag
            if change > EPS:
                steps.append(_opened(before, piece, everybody))
            elif change < -EPS:
                steps.append(self._closed(before.end, piece.start, -change))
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
        for stretch in self._landed:
            start = max(stretch.begins, after)
            if min(stretch.ends, until) - start > EPS:
                return Cut("", min(start, until - sec), sec, None)
        return Cut("", until - sec, sec, None)

    def _do(self, step: Cut | Opened) -> None:
        for clock in (self.now, self._landed):
            if isinstance(step, Cut):
                clock.make(step)
            else:
                clock.open(step.at, step.sec)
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
                at = self.now.place(session_sec + side)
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
                self._do(Opened(at, at, missing))
                moved += missing
        return start

    def _was_there(self, start: float, end: float, later: Sequence[tuple[float, float]]) -> bool:
        """Whether something from there on the clock plays now, or was cut later."""
        for first, last in self.now.between(start, end):
            if last - first > EPS and any(
                min(last, b) - max(first, a) > EPS for a, b in (*self._there, *later)
            ):
                return True
        return False

    def _quiet(self, at: float, *, before: bool) -> float:
        """How long nothing of the person plays right before or after *at*."""
        if before:
            ends = [min(s.ends, at) for s in self._landed if s.begins < at - EPS]
            return at - max(ends, default=float("-inf"))
        starts = [max(s.begins, at) for s in self._landed if s.ends > at + EPS]
        return min(starts, default=float("inf")) - at
