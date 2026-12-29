"""Comments between the version a guest hears and the episode as it is now.

A link pinned to a published version, or paused, keeps playing an older cut of the episode. A
second there is not the same second of the live timeline once the host has edited, so what a
guest posts is anchored to the audio *they* hear, and what they read is placed in it again.
"""

from __future__ import annotations

import logging
import math
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cached_property
from typing import Any, NamedTuple

from podcast_mcp.edits.comment_anchor_points import (
    anchor_interval_to_sources,
    anchor_names,
    point_plays,
    resolve_point_anchors,
)
from podcast_mcp.edits.comment_anchors import resolve_comment_from_anchors
from podcast_mcp.edits.comment_time_mentions import (
    TypedTime,
    extract_comment_time_mentions,
)
from podcast_mcp.edits.timeline_moves import TimelineMove, is_taken_out, ranges_after, time_after
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    CommentReply,
    CommentSourceAnchor,
    CommentTimeMention,
    EpisodeProject,
    TimelineComment,
    Track,
    TrackRole,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.timeline import TimelineSection

log = logging.getLogger(__name__)

_EPS = 1e-6
# A range ends with the audio before its last second, not with what comes after a cut there.
_END_STEP = 1e-3
# How many clip edges on each side of a second tell how far the show around it moved.
_NEAR = 24
# Moves this close are one move: lining up a track shifts its words by some hundredths.
_SAME_MOVE = 0.1
# Two speakers have about as many edges each, so a few more are no sign of who moved.
_CLEARLY = 1.5


def heard_episode(project: EpisodeProject, view: Mapping[str, Any]) -> EpisodeProject:
    """*project* with the clips of a published ``ProjectView``, for reading its timeline only."""
    lanes = {
        tid: [clip for row in rows if (clip := _heard_clip(row)) is not None]
        for tid, rows in view["clips"]["tracks"].items()
    }
    # A track the host has removed since still plays in the published view.
    gone = [
        Track(id=row["id"], label=row["label"], role=TrackRole(row["role"]))
        for row in view["tracks"]
        if project.track_by_id(row["id"]) is None
    ]
    return _with_lanes(project, lanes, gone)


def seen_episode(project: EpisodeProject, timeline: TimelineSection) -> EpisodeProject:
    """*project* with the clips of the *timeline* it had at another step of History."""
    lanes: dict[str, list[Clip]] = {}
    for clip in timeline.clips:
        lanes.setdefault(clip.track_id, []).append(clip)
    gone = [track for track in timeline.tracks if project.track_by_id(track.id) is None]
    return _with_lanes(project, lanes, gone)


def _with_lanes(
    project: EpisodeProject, lanes: Mapping[str, Sequence[Clip]], gone: Sequence[Track]
) -> EpisodeProject:
    clips = [clip for tid, lane in lanes.items() for clip in _heard_lane(project, tid, lane)]
    timeline = project.timeline.model_copy(
        update={"clips": clips, "tracks": [*project.tracks, *gone]}
    )
    return project.model_copy(update={"timeline": timeline})


def _heard_lane(project: EpisodeProject, track_id: str, clips: Sequence[Clip]) -> list[Clip]:
    # Putting a cleaned copy in the place of a track's recording drops its name from the clips.
    unnamed = {c.id for c in project.clips if c.track_id == track_id and c.source_id is None}
    replaced = {clip.source_id for clip in clips if clip.id in unnamed}
    return [
        clip.model_copy(update={"source_id": None}) if clip.source_id in replaced else clip
        for clip in clips
    ]


def _heard_clip(row: Mapping[str, Any]) -> Clip | None:
    try:
        return Clip(
            id=row["id"],
            track_id=row["track_id"],
            source_id=row.get("source_id"),
            source_start=row["source_start"],
            source_end=row["source_end"],
            timeline_start=row["timeline_start"],
            timing=_timing(row.get("timing")),
        )
    except (KeyError, ValueError):
        # The page still shows this version. A comment on this clip goes to the audio beside it.
        log.warning("a clip of a published timeline could not be read", exc_info=True)
        return None


def _timing(row: Mapping[str, Any] | None) -> ClipTiming | None:
    if row is None:
        return None
    steps = [
        # A row leaves out the quiet span that a skip needs, so the skip itself stands in for it.
        {**step, "quiet": {"start_s": step["at"], "end_s": step["at"] - step["delta_sec"]}}
        if step["delta_sec"] < 0
        else step
        for step in row["steps"]
    ]
    return ClipTiming.model_validate({"steps": steps, "drift_ppm": row.get("drift_ppm", 0.0)})


class CommentMap:
    """Where a comment made on ``here`` belongs on ``there``, two cuts of one episode."""

    def __init__(self, here: EpisodeProject, there: EpisodeProject) -> None:
        self._here = here
        self._there = there
        self._from = SessionTimeline(here, frozen=True)
        self._to = SessionTimeline(there, frozen=True)
        self._hits: dict[float, float | None] = {}
        self._played: dict[float, list[float]] = {}

    def second(self, sec: float) -> float:
        """The second of ``there`` that plays what ``here`` plays at *sec*.

        Any other second keeps its distance to the nearest audio both play, but stays between the
        ones before and after it: a cut gives its seam, a pause or a retake a place inside.
        """
        hit = self._hit(sec)
        if hit is not None:
            return hit
        at = bisect_right(self._edges, sec)
        before = self._first_hit(reversed(self._edges[:at]))
        after = self._first_hit(iter(self._edges[at:]))
        if before is None and after is None:
            return sec
        left = math.inf if before is None else sec - before[0]
        right = math.inf if after is None else after[0] - sec
        low = 0.0 if before is None else before[1]
        high = max(low, self._end) if after is None else after[1]
        moved = low + left if left <= right else high - right
        return min(max(moved, low), high) if low <= high else max(0.0, moved)

    def _first_hit(self, edges: Iterable[float]) -> tuple[float, float] | None:
        return next(((edge, hit) for edge in edges if (hit := self._hit(edge)) is not None), None)

    def place(self, comment: TimelineComment) -> TimelineComment:
        """*comment*, whose times are seconds of ``here``, with its times on ``there``."""
        spans = [
            RangeInterval(start=start, end=end)
            for span in comment.timeline_spans
            for start, end in [self._range(float(span.start), float(span.end))]
            if end > start + _EPS
        ]
        start, end = self._range(comment.timeline_start, comment.timeline_end)
        # The nearest play wins where audio plays twice, so the anchors start from the right one.
        moved = comment.model_copy(
            update={
                "timeline_start": start,
                "timeline_end": end if end > start + _EPS else None,
                "timeline_spans": sorted(spans, key=lambda span: span.start),
                "time_mentions": [
                    mention.model_copy(update={"timeline_sec": self.second(mention.timeline_sec)})
                    for mention in comment.time_mentions
                ],
            }
        )
        return resolve_comment_from_anchors(self._there, moved, timeline=self._to)

    def anchors(self, comment: TimelineComment) -> list[CommentSourceAnchor]:
        """The audio that ``here`` plays at the times of *comment*."""
        return anchor_interval_to_sources(
            self._here,
            comment.timeline_start,
            comment.timeline_end,
            timeline_spans=comment.timeline_spans,
            track_ids=comment.track_ids,
            timeline=self._from,
        )

    def typed(self, sec: float) -> TypedTime:
        """The time on ``there`` of a time typed on ``here``."""
        anchors = anchor_interval_to_sources(self._here, sec, None, timeline=self._from)
        near = self.second(sec)
        hit = resolve_point_anchors(self._to, anchors, near) if anchors else None
        return TypedTime(near if hit is None else hit, anchors, bool(anchors) and hit is None)

    def _range(self, start: float, end: float | None) -> tuple[float, float]:
        first = self.second(start)
        if end is None or end <= start + _EPS:
            return first, first
        return first, round(self.second(end - _END_STEP) + _END_STEP, 6)

    def _hit(self, sec: float) -> float | None:
        if sec not in self._hits:
            plays = self._plays(sec)
            self._hits[sec] = self._with_the_show(sec, plays) if plays else None
        return self._hits[sec]

    def _plays(self, sec: float) -> list[float]:
        """Where ``there`` plays what each speaker says at *sec* of ``here``."""
        if sec not in self._played:
            self._played[sec] = [
                play
                for anchor in anchor_interval_to_sources(self._here, sec, None, timeline=self._from)
                if (play := resolve_point_anchors(self._to, [anchor], self._same_play(anchor, sec)))
                is not None
            ]
        return self._played[sec]

    def _with_the_show(self, sec: float, plays: Sequence[float]) -> float:
        """The one of *plays* that moved as the show around it did, when a voice moved by itself.

        That is the one that moved least, unless clearly more of the audio near it moved as
        another did: after an intro was put in front, say.
        """
        least = min(plays, key=lambda play: abs(play - sec))
        if max(plays) - min(plays) < _EPS:
            return least
        at = bisect_right(self._edges, sec)
        moves = [
            play - edge
            for edge in self._edges[max(0, at - _NEAR) : at + _NEAR]
            for play in self._plays(edge)
        ]

        def alike(play: float) -> int:
            return sum(abs(move - (play - sec)) <= _SAME_MOVE for move in moves)

        most = max(plays, key=alike)
        return most if alike(most) > _CLEARLY * alike(least) else least

    def _same_play(self, anchor: CommentSourceAnchor, sec: float) -> float:
        """The same one of several plays of *anchor*, counted from the start, or *sec*."""
        here, there = (
            sorted(float(start) for start, _end in point_plays(timeline, anchor))
            for timeline in (self._from, self._to)
        )
        if not here or len(here) != len(there):
            return sec
        return there[min(range(len(here)), key=lambda n: abs(here[n] - sec))]

    @cached_property
    def _end(self) -> float:
        return max((clip.timeline_end for clip in self._there.clips), default=0.0)

    @cached_property
    def _edges(self) -> list[float]:
        """The seconds of ``here`` where audio that ``there`` still plays starts or ends."""
        found: set[float] = set()
        for track in self._here.tracks:
            for span in self._to.lane_clip_spans(track.id):
                for piece in self._from.source_pieces(
                    track.id,
                    float(span.source_start),
                    float(span.source_end),
                    source_ids=anchor_names(self._from, track.id, span.clip.source_id),
                    selected=True,
                ):
                    found.add(float(piece.timeline_start))
                    found.add(float(piece.timeline_end) - _END_STEP)
        return sorted(found)


class Version:
    """An episode that may play what a post is about, looked up only when it is needed.

    ``moves`` lead there from the show that the times of the post were read on. Either is None
    when History doesn't know it.
    """

    def __init__(
        self,
        episode: Callable[[], EpisodeProject | None],
        moves: Callable[[], Sequence[TimelineMove] | None] = tuple,
    ) -> None:
        self._episode = episode
        self._moves = moves

    @cached_property
    def episode(self) -> EpisodeProject | None:
        return self._episode()

    @cached_property
    def moves(self) -> Sequence[TimelineMove] | None:
        return self._moves()


class _Heard(NamedTuple):
    """What a post is about, in the version that plays the most of it."""

    places: CommentMap
    moves: Sequence[TimelineMove]


class _Post:
    """Takes the times of a post to *project*, each from the first of *versions* that plays it.

    The first one can be read. The others are for what it doesn't play.
    """

    def __init__(self, project: EpisodeProject, versions: Sequence[Version]) -> None:
        self._project = project
        self._versions = versions
        self._maps: dict[Version, CommentMap] = {}

    def _heard(self, version: Version) -> _Heard | None:
        if version.moves is None or version.episode is None:
            return None
        if version not in self._maps:
            self._maps[version] = CommentMap(version.episode, self._project)
        return _Heard(self._maps[version], version.moves)

    def _best(self, left: Callable[[Sequence[TimelineMove]], float], whole: float) -> _Heard | None:
        """The first version with the *whole* of something *left*, or else the one with the most."""
        best, most = None, 0.0
        for version in self._versions:
            part = 0.0 if version.moves is None else left(version.moves)
            if part > most + _EPS and (heard := self._heard(version)) is not None:
                best, most = heard, part
                if part >= whole - _EPS:
                    break
        return best

    def _playing(self, sec: float) -> _Heard | None:
        return self._best(lambda moves: 0.0 if is_taken_out(sec, moves) else 1.0, 1.0)

    def _seam(self, sec: float) -> float:
        """Where the audio at *sec* was, which is cut now."""
        first = self._heard(self._versions[0])
        return sec if first is None else first.places.second(time_after(sec, first.moves))

    def comment(self, comment: TimelineComment) -> TimelineComment:
        ranges = _ranges_of(comment)
        heard = (
            self._best(lambda moves: _long(ranges_after(ranges, moves)), _long(ranges))
            if ranges
            else self._playing(comment.timeline_start)
        )
        anchors: list[CommentSourceAnchor] = []
        if heard is not None:
            moved = _read_at(comment, heard.moves)
            anchors = heard.places.anchors(moved)
            placed = heard.places.place(
                moved.model_copy(update={"source_anchors": anchors, "time_mentions": []})
            )
            if not placed.audio_removed:
                return placed
        return comment.model_copy(
            update={
                "timeline_start": self._seam(comment.timeline_start),
                "timeline_end": None,
                "timeline_spans": [],
                "source_anchors": anchors,
                "audio_removed": True,
                "time_mentions": [],
            }
        )

    def typed(self, text: str, reply_id: str | None = None) -> list[CommentTimeMention]:
        return extract_comment_time_mentions(
            self._project, text, reply_id=reply_id, look_up=self._time
        )

    def _time(self, sec: float) -> TypedTime:
        heard = self._playing(sec)
        at = (
            TypedTime(sec, [], True)
            if heard is None
            else heard.places.typed(time_after(sec, heard.moves))
        )
        return at._replace(sec=self._seam(sec)) if at.audio_removed else at


def anchor_to_heard(
    project: EpisodeProject, comment: TimelineComment, versions: Sequence[Version]
) -> TimelineComment:
    """Keep *comment*, just added with seconds of another show, at the audio they name there.

    *versions* are episodes that may play it, the likeliest first. That one can be read.
    """
    post = _Post(project, versions)
    placed = post.comment(comment).model_copy(update={"time_mentions": post.typed(comment.body)})
    project.comments = sorted(
        (placed if row.id == comment.id else row for row in project.comments),
        key=lambda row: (row.timeline_start, row.created_at),
    )
    return placed


def anchor_reply_to_heard(
    project: EpisodeProject,
    comment: TimelineComment,
    reply: CommentReply,
    versions: Sequence[Version],
) -> None:
    """Point the times typed in *reply* at the audio they name, as :func:`anchor_to_heard` does."""
    others = [mention for mention in comment.time_mentions if mention.reply_id != reply.id]
    comment.time_mentions = others + _Post(project, versions).typed(reply.body, reply.id)


def _ranges_of(comment: TimelineComment) -> list[tuple[float, float]]:
    if comment.timeline_end is None or comment.timeline_end <= comment.timeline_start + _EPS:
        return []
    asked = [(span.start, span.end) for span in comment.timeline_spans]
    return asked or [(comment.timeline_start, comment.timeline_end)]


def _long(ranges: Sequence[tuple[float, float]]) -> float:
    return sum(end - start for start, end in ranges)


def _read_at(comment: TimelineComment, moves: Sequence[TimelineMove]) -> TimelineComment:
    """*comment* with its times taken along with *moves*. A range torn apart becomes several."""
    if not moves:
        return comment
    ranges = ranges_after(_ranges_of(comment), moves)
    if not ranges:
        return comment.model_copy(
            update={"timeline_start": time_after(comment.timeline_start, moves)}
        )
    several = bool(comment.timeline_spans) or len(ranges) > 1
    return comment.model_copy(
        update={
            "timeline_start": ranges[0][0],
            "timeline_end": ranges[-1][1],
            "timeline_spans": [RangeInterval(start=a, end=b) for a, b in ranges] if several else [],
        }
    )


def comments_in_version(
    project: EpisodeProject, comments: list[TimelineComment], view: Mapping[str, Any]
) -> list[TimelineComment]:
    """Live *comments* at the seconds where the published *view* plays their audio."""
    if not comments:
        return []
    places = CommentMap(project, heard_episode(project, view))
    return sorted(
        (places.place(comment) for comment in comments),
        key=lambda comment: (comment.timeline_start, comment.created_at),
    )
