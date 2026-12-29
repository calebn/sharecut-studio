"""Comments, and the times typed in them, that go with a clip to another track."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.comment_anchor_points import anchor_names, joined_to_fit
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, CommentSourceAnchor, EpisodeProject, TimelineComment

_EPS = 1e-6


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
    if moved:
        project.review.comments = [
            _followed(project, comment, moved) for comment in project.review.comments
        ]


def _followed(
    project: EpisodeProject, comment: TimelineComment, moved: list[_Moved]
) -> TimelineComment:
    start = comment.timeline_start
    anchors = _on_new_tracks(
        project, comment.source_anchors, start, comment.timeline_end or start, moved
    )
    mentions = [
        mention.model_copy(
            update={
                "source_anchors": _on_new_tracks(
                    project,
                    mention.source_anchors,
                    mention.timeline_sec,
                    mention.timeline_sec,
                    moved,
                )
            }
        )
        for mention in comment.time_mentions
    ]
    return comment.model_copy(
        update={
            "source_anchors": anchors,
            "time_mentions": mentions,
            "track_ids": _named_tracks(comment, anchors, moved),
        }
    )


def _named_tracks(
    comment: TimelineComment, anchors: list[CommentSourceAnchor], moved: list[_Moved]
) -> list[str]:
    if anchors == comment.source_anchors:
        return comment.track_ids
    on = {anchor.track_id for anchor in anchors}
    before = {anchor.track_id for anchor in comment.source_anchors}
    named: list[str] = []
    for track_id in comment.track_ids:
        joined = [m.now.track_id for m in moved if m.was.track_id == track_id]
        gone = track_id in before and track_id not in on
        named += [*([] if gone else [track_id]), *(t for t in joined if t in on - before)]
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
