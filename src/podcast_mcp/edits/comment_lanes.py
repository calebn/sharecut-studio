"""Comments, and the times typed in them, that go with their audio to another track."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.comment_anchor_points import anchor_names, joined_to_fit
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.split_lanes import covers, word_middle
from podcast_mcp.models import Clip, CommentSourceAnchor, EpisodeProject, TimelineComment
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

_EPS = 1e-6

Span = tuple[float, float]
_Reanchor = Callable[[list[CommentSourceAnchor], float, float], list[CommentSourceAnchor]]


@dataclass(frozen=True)
class _Moved:
    """A clip as it was on the track it left, and what it plays now."""

    was: Clip
    names: frozenset[str | None]
    now: Clip


@contextmanager
def comments_follow_moves(
    project: EpisodeProject, moves: Sequence[Mapping[str, Any]]
) -> Iterator[None]:
    """Move clips to other tracks with the comments on them.

    A comment names the track that plays its audio. Only the part of it that a clip takes along
    changes track, so another place that plays the same recording keeps its own comments.
    """
    lanes = {str(move["clip_id"]): str(move["track_id"]) for move in moves}
    timeline = SessionTimeline(project, frozen=True)
    left = {
        clip.id: (clip.model_copy(), anchor_names(timeline, clip.track_id, clip.source_id))
        for clip in project.clips
        if project.review.comments and lanes.get(clip.id, clip.track_id) != clip.track_id
    }
    yield
    moved = [_Moved(*left[clip.id], clip) for clip in project.clips if clip.id in left]
    if not moved:
        return

    def reanchor(
        anchors: list[CommentSourceAnchor], start: float, end: float
    ) -> list[CommentSourceAnchor]:
        return _on_new_tracks(project, anchors, start, end, moved)

    went: dict[str, list[str]] = {}
    for clip in moved:
        went.setdefault(clip.was.track_id, []).append(clip.now.track_id)
    project.review.comments = [
        _followed(comment, reanchor, went) for comment in project.review.comments
    ]


def hand_comments(
    project: EpisodeProject,
    lane: str,
    owned: Mapping[str, Sequence[Span]],
    *,
    within: Sequence[Span] = ((0.0, math.inf),),
) -> None:
    """Put the comments on ``lane``'s own recording on the lane that ``owned`` gives the audio.

    Only those that touch ``within``.

    The lanes of a split play one recording in step, so the times stay. A comment on words goes
    to who says them, and not also to the lane that has the breath before or after.
    """
    if not project.review.comments:
        return
    own = project.equivalent_source_ids(lane, None) | {None}
    transcripts = {name: project.transcript_for_source(name, None) for name in owned}
    said = {
        name: sorted(word_middle(word) for word in transcript.words) if transcript else []
        for name, transcript in transcripts.items()
    }

    def reanchor(
        anchors: list[CommentSourceAnchor], _start: float, _end: float
    ) -> list[CommentSourceAnchor]:
        out: list[CommentSourceAnchor] = []
        for anchor in anchors:
            first = anchor.source_start
            last = max(first + _EPS, anchor.source_end or 0.0)
            mine = anchor.track_id == lane and anchor.source_id in own
            mine = mine and any(a < last and first < b for a, b in within)
            out += _handed(anchor, owned, said) if mine else [anchor]
        return joined_to_fit(_whole_again(out)) if out != anchors else anchors

    project.review.comments = [
        _followed(comment, reanchor, {lane: list(owned)}) for comment in project.review.comments
    ]


def _handed(
    anchor: CommentSourceAnchor,
    owned: Mapping[str, Sequence[Span]],
    said: Mapping[str, Sequence[float]],
) -> list[CommentSourceAnchor]:
    first, last = anchor.source_start, anchor.source_end
    if last is None or last <= first + _EPS:
        on = next((lane for lane, spans in owned.items() if covers(spans, first)), anchor.track_id)
        return [anchor.model_copy(update={"track_id": on})]
    parts = {lane: intersect_intervals([(first, last)], spans) for lane, spans in owned.items()}
    talks = [
        lane for lane, spans in parts.items() if any(covers(spans, middle) for middle in said[lane])
    ] or sorted(parts, key=lambda lane: sum(a - b for a, b in parts[lane]))[:1]
    rest = subtract_intervals([(first, last)], [span for lane in talks for span in parts[lane]])
    parts[talks[0]] = merge_intervals([*parts[talks[0]], *rest])
    return [
        anchor.model_copy(update={"track_id": lane, "source_start": a, "source_end": b})
        for a, b, lane in sorted((a, b, lane) for lane in talks for a, b in parts[lane])
        if b > a + _EPS
    ]


def _whole_again(anchors: list[CommentSourceAnchor]) -> list[CommentSourceAnchor]:
    """``anchors``, with those that go on where another one of the lane ends made into one."""
    out: list[CommentSourceAnchor] = []
    for anchor in anchors:
        for n, other in enumerate(out):
            if (other.track_id, other.source_id) != (anchor.track_id, anchor.source_id):
                continue
            if other.source_end is None or anchor.source_end is None:
                continue
            low, high = sorted((other, anchor), key=lambda a: a.source_start)
            if abs((low.source_end or 0.0) - high.source_start) <= _EPS:
                out[n] = low.model_copy(update={"source_end": high.source_end})
                break
        else:
            out.append(anchor)
    return out


def _followed(
    comment: TimelineComment, reanchor: _Reanchor, went: Mapping[str, Sequence[str]]
) -> TimelineComment:
    """``went`` names the tracks that audio of each track may have gone to."""
    start = comment.timeline_start
    anchors = reanchor(comment.source_anchors, start, comment.timeline_end or start)
    mentions = [
        mention.model_copy(
            update={
                "source_anchors": reanchor(
                    mention.source_anchors, mention.timeline_sec, mention.timeline_sec
                )
            }
        )
        for mention in comment.time_mentions
    ]
    return comment.model_copy(
        update={
            "source_anchors": anchors,
            "time_mentions": mentions,
            "track_ids": _named_tracks(comment, anchors, went),
        }
    )


def _named_tracks(
    comment: TimelineComment, anchors: list[CommentSourceAnchor], went: Mapping[str, Sequence[str]]
) -> list[str]:
    if anchors == comment.source_anchors:
        return comment.track_ids
    on = {anchor.track_id for anchor in anchors}
    before = {anchor.track_id for anchor in comment.source_anchors}
    named: list[str] = []
    for track_id in comment.track_ids:
        gone = track_id in before and track_id not in on
        named += [] if gone else [track_id]
        named += [t for t in went.get(track_id, ()) if t in on - before]
    return list(dict.fromkeys(named))


def _on_new_tracks(
    project: EpisodeProject,
    anchors: list[CommentSourceAnchor],
    start: float,
    end: float,
    moved: list[_Moved],
) -> list[CommentSourceAnchor]:
    over = [
        m
        for m in moved
        if start <= m.was.timeline_end + _EPS and end >= m.was.timeline_start - _EPS
    ]
    stays, goes = list(anchors), list[CommentSourceAnchor]()
    for move in over:
        kept: list[CommentSourceAnchor] = []
        for anchor in stays:
            left, taken = _split(project, anchor, move)
            kept += left
            goes += taken
        stays = kept
    return joined_to_fit([*stays, *goes]) if goes else anchors


def _split(
    project: EpisodeProject, anchor: CommentSourceAnchor, move: _Moved
) -> tuple[list[CommentSourceAnchor], list[CommentSourceAnchor]]:
    """The parts of an anchor that stay on the old track, and the part the clip took along."""
    was = move.was
    if anchor.track_id != was.track_id or anchor.source_id not in move.names:
        return [anchor], []
    target = {"track_id": move.now.track_id, "source_id": move.now.source_id}
    first, last = anchor.source_start, anchor.source_end
    if last is None or last <= first + _EPS:
        inside = was.source_start - _EPS <= first < was.source_end - _EPS
        at_end = abs(first - was.source_end) <= _EPS and not _plays(project, move, first)
        if inside or at_end:
            return [], [anchor.model_copy(update=target)]
        return [anchor], []
    low, high = max(first, was.source_start), min(last, was.source_end)
    if high <= low + _EPS:
        return [anchor], []
    left = [
        anchor.model_copy(update={"source_start": a, "source_end": b})
        for a, b in ((first, low), (high, last))
        if b > a + _EPS
    ]
    return left, [anchor.model_copy(update={**target, "source_start": low, "source_end": high})]


def _plays(project: EpisodeProject, move: _Moved, at: float) -> bool:
    return any(
        clip.track_id == move.was.track_id
        and clip.source_id in move.names
        and clip.source_start - _EPS <= at < clip.source_end - _EPS
        for clip in project.clips
    )


def comments_to_lane(project: EpisodeProject, lane: str, to: str) -> None:
    """Put every comment on ``lane`` on ``to``, which has all of its audio now."""
    project.review.comments = [with_lane(comment, lane, to) for comment in project.review.comments]


def with_lane(comment: TimelineComment, lane: str, to: str) -> TimelineComment:
    def reanchor(
        anchors: list[CommentSourceAnchor], _start: float, _end: float
    ) -> list[CommentSourceAnchor]:
        if all(anchor.track_id != lane for anchor in anchors):
            return anchors
        out: list[CommentSourceAnchor] = []
        for anchor in anchors:
            moved = (
                anchor.model_copy(update={"track_id": to}) if anchor.track_id == lane else anchor
            )
            if moved not in out:
                out.append(moved)
        return _whole_again(out)

    named = [to if track_id == lane else track_id for track_id in comment.track_ids]
    followed = _followed(comment, reanchor, {lane: [to]})
    return followed.model_copy(update={"track_ids": list(dict.fromkeys(named))})
