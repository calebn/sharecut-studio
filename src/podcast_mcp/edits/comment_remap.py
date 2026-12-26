"""Remap timeline-anchored intervals after a ripple cut or an insert.

Used for review comments and chapter markers so absolute timeline times stay
aligned with what guests hear after material is removed or opened.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.comment_time_mentions import remap_removed_mentions_for_cut
from podcast_mcp.edits.interval_remap import (
    end_after_insert,
    moved_by_segment,
    remap_interval_for_cut,
    remap_interval_for_replace,
    start_after_insert,
)
from podcast_mcp.edits.ripple import TrimPlan
from podcast_mcp.edits.timeline_follow import follow_cuts, follow_move, follow_opened_time
from podcast_mcp.edits.timeline_moves import (
    CutOut,
    Opened,
    Swapped,
    TimelineMove,
    note_moves,
)
from podcast_mcp.models import ChapterMarker, EditMode, EpisodeProject, TimelineComment
from podcast_mcp.models.editorial import RangeInterval

_EPS = 1e-9


def remap_comments_for_cut(
    comments: list[TimelineComment],
    cut_start: float,
    cut_end: float,
) -> list[TimelineComment]:
    out: list[TimelineComment] = []
    for c in comments:
        mentions = (
            remap_removed_mentions_for_cut(
                c.time_mentions, [(cut_start, cut_end)], remap_interval_for_cut
            )
            if c.time_mentions
            else c.time_mentions
        )
        remapped = remap_interval_for_cut(c.timeline_start, c.timeline_end, cut_start, cut_end)
        if remapped is None:
            if c.source_anchors or c.audio_removed:
                out.append(
                    c.model_copy(
                        update={
                            "timeline_start": max(0.0, cut_start),
                            "timeline_end": None,
                            "timeline_spans": [],
                            "audio_removed": True,
                            "time_mentions": mentions,
                        }
                    )
                )
            continue
        out.append(
            c.model_copy(
                update={
                    "timeline_start": remapped.start,
                    "timeline_end": remapped.end,
                    "timeline_spans": [
                        RangeInterval(start=span.start, end=span.end)
                        for old in c.timeline_spans
                        if (span := remap_interval_for_cut(old.start, old.end, cut_start, cut_end))
                        and span.end is not None
                    ],
                    "time_mentions": mentions,
                }
            )
        )
    return out


def chapter_fates_for_cut(
    chapters: Sequence[ChapterMarker],
    cut_start: float,
    cut_end: float,
    *,
    collapse: bool = True,
) -> list[float | None]:
    fates: list[float | None] = []
    for chapter in chapters:
        remapped = remap_interval_for_cut(chapter.time, None, cut_start, cut_end)
        fates.append(None if remapped is None else remapped.start)
    if collapse:
        for index in collapse_shared_seconds(chapters, fates):
            fates[index] = None
    return fates


def remap_chapters_for_cut(
    chapters: list[ChapterMarker],
    cut_start: float,
    cut_end: float,
    *,
    collapse: bool = True,
) -> list[ChapterMarker]:
    fates = chapter_fates_for_cut(chapters, cut_start, cut_end, collapse=collapse)
    return [
        chapter.model_copy(update={"time": at})
        for chapter, at in zip(chapters, fates, strict=True)
        if at is not None
    ]


def _named(track_ids: Collection[str] | None) -> tuple[str, ...] | None:
    return None if track_ids is None else tuple(track_ids)


def remap_review_anchors_for_cuts(
    project: EpisodeProject,
    cuts: list[tuple[float, float]],
    *,
    collapse: bool = True,
    sync: bool = True,
    track_ids: Collection[str] | None = None,
) -> None:
    """Apply successive cut remaps to comments, chapters and waiting suggestions (mutates project).

    Cuts are absolute times on the pre-batch timeline. Apply right-to-left so
    each cut's coordinates remain valid after later (higher) cuts are applied.
    ``sync=False`` leaves the last step to a caller that has more to move. ``track_ids``
    are the tracks that rippled (:mod:`timeline_follow`).
    """
    if not cuts:
        if sync:
            sync_comment_anchors(project)
        return
    from podcast_mcp.edits.program_remap import remap_project_program_for_cuts

    note_moves(project, CutOut(tuple(cuts), collapse, _named(track_ids)))
    remap_project_program_for_cuts(project, cuts)
    comments = list(project.review.comments)
    chapters = list(project.editorial.chapters)
    for cut_start, cut_end in sorted(cuts, key=lambda r: r[0], reverse=True):
        comments = remap_comments_for_cut(comments, cut_start, cut_end)
        chapters = remap_chapters_for_cut(chapters, cut_start, cut_end, collapse=collapse)
    project.review.comments = comments
    project.editorial.chapters = chapters
    follow_cuts(project, cuts, track_ids)
    if sync:
        sync_comment_anchors(project)


def _shifted_range(
    span: RangeInterval, at_time: float, duration_sec: float
) -> RangeInterval | None:
    start = start_after_insert(span.start, at_time, duration_sec)
    end = end_after_insert(span.start, span.end, at_time, duration_sec)
    return RangeInterval(start=start, end=end) if end > start + _EPS else None


def _shifted_comment_end(c: TimelineComment, at_time: float, duration_sec: float) -> float | None:
    if c.timeline_end is None:
        return None
    end = end_after_insert(c.timeline_start, c.timeline_end, at_time, duration_sec)
    start = start_after_insert(c.timeline_start, at_time, duration_sec)
    return end if end > start + _EPS else None


def shift_review_anchors_for_insert(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    *,
    sync: bool = True,
    track_ids: Collection[str] | None = None,
) -> None:
    """Move comments, chapters and waiting suggestions for a gap opened at ``at_time`` (mutates project).

    An interval starting at or after the point moves; one the point falls inside grows.
    ``sync=False`` leaves the last step to a caller that has more to move. ``track_ids``
    are the tracks that rippled (:mod:`timeline_follow`).
    """
    from podcast_mcp.edits.program_remap import shift_project_program_for_insert

    note_moves(project, Opened(at_time, duration_sec, _named(track_ids)))
    shift_project_program_for_insert(project, at_time, duration_sec)
    project.review.comments = [
        c.model_copy(
            update={
                "timeline_start": start_after_insert(c.timeline_start, at_time, duration_sec),
                "timeline_end": _shifted_comment_end(c, at_time, duration_sec),
                "timeline_spans": [
                    r
                    for span in c.timeline_spans
                    if (r := _shifted_range(span, at_time, duration_sec))
                ],
                "time_mentions": [
                    m.model_copy(
                        update={
                            "timeline_sec": max(
                                0.0, start_after_insert(m.timeline_sec, at_time, duration_sec)
                            )
                        }
                    )
                    for m in c.time_mentions
                ],
            }
        )
        for c in project.review.comments
    ]
    project.editorial.chapters = [
        ch.model_copy(update={"time": start_after_insert(ch.time, at_time, duration_sec)})
        for ch in project.editorial.chapters
    ]
    follow_opened_time(project, at_time, duration_sec, track_ids)
    if sync:
        sync_comment_anchors(project)


def move_review_anchors_with_segment(
    project: EpisodeProject, start: float, end: float, insert_at: float
) -> None:
    """Follow ``[start, end)`` to ``insert_at``, a time on the timeline without it (mutates project).

    A chapter in the segment moves with it, and so does a comment, a waiting suggestion, a camera
    shot or an overlay on the picture.
    """
    from podcast_mcp.edits.program_remap import (
        put_overlays_back,
        put_shots_back,
        take_overlays_within,
        take_shots_within,
    )

    offset = insert_at - start
    if abs(offset) <= _EPS:
        follow_move(project, start, end, insert_at)
        sync_comment_anchors(project)
        return

    def inside(at: float, until: float | None = None) -> bool:
        return start - _EPS <= at < end - _EPS and (until is None or until <= end + _EPS)

    def landed(at: float) -> float:
        return moved_by_segment(at, start, end, insert_at)

    before = project.review.comments
    carried = [
        c.model_copy(
            update={
                "timeline_start": landed(c.timeline_start),
                "timeline_end": None if c.timeline_end is None else c.timeline_end + offset,
                "timeline_spans": [
                    RangeInterval(start=max(span.start + offset, 0.0), end=span.end + offset)
                    for span in c.timeline_spans
                ],
            }
        )
        for c in before
        if inside(c.timeline_start, c.timeline_end)
    ]
    carried_ids = {c.id for c in carried}
    project.review.comments = [c for c in before if c.id not in carried_ids]
    chapters = project.editorial.chapters
    times = [landed(ch.time) for ch in chapters]
    dropped = collapse_shared_seconds(chapters, times)
    project.editorial.chapters = []
    overlays = take_overlays_within(project, start, end)
    shots = take_shots_within(project, start, end)
    # What follows the audio itself goes in one step below, not through these two.
    remap_review_anchors_for_cuts(project, [(start, end)], sync=False, track_ids=())
    shift_review_anchors_for_insert(project, insert_at, end - start, sync=False, track_ids=())
    put_overlays_back(project, overlays, offset)
    put_shots_back(project, shots, offset)
    follow_move(project, start, end, insert_at)
    project.editorial.chapters = sorted(
        (
            ch.model_copy(update={"time": at})
            for index, (ch, at) in enumerate(zip(chapters, times, strict=True))
            if index not in dropped
        ),
        key=lambda ch: ch.time,
    )
    after = {c.id: c for c in [*project.review.comments, *carried]}
    project.review.comments = [
        after[c.id].model_copy(
            update={
                "time_mentions": [
                    m.model_copy(update={"timeline_sec": landed(m.timeline_sec)})
                    for m in c.time_mentions
                ]
            }
        )
        for c in before
        if c.id in after
    ]
    sync_comment_anchors(project)


def follow_trim(project: EpisodeProject, plan: TrimPlan) -> None:
    """Move everything a time is written on with a trim's timeline (mutates project).

    A chapter at 0 stays there when the episode's start is dragged out: it marks the start.
    """
    if plan.removal is not None:
        remap_review_anchors_for_cuts(project, list(plan.removal.spans), track_ids=plan.track_ids)
    elif plan.mode is EditMode.RIPPLE and plan.delta > 0:
        opening = plan.edge == "in" and plan.instant <= _EPS
        first = [ch.time <= _EPS for ch in project.editorial.chapters]
        shift_review_anchors_for_insert(project, plan.instant, plan.delta, track_ids=plan.track_ids)
        if opening:
            project.editorial.chapters = [
                ch.model_copy(update={"time": 0.0}) if at_zero else ch
                for ch, at_zero in zip(project.editorial.chapters, first, strict=True)
            ]
    else:
        sync_comment_anchors(project)


def remap_review_anchors_for_replace(
    project: EpisodeProject,
    from_sec: float,
    to_sec: float,
    new_length: float,
) -> list[str]:
    """Move comments (with their spans) and chapters for a replaced range (mutates project).

    Every comment is kept; of chapters the replace squeezes into one printed second only the
    latest stays. Returns the ids of comments that started inside the range and were moved to
    its start.
    """
    from podcast_mcp.edits.program_remap import remap_project_program_for_replace

    note_moves(project, Swapped(from_sec, to_sec, new_length))
    remap_project_program_for_replace(project, from_sec, to_sec, new_length)
    clamped: list[str] = []
    comments: list[TimelineComment] = []
    for comment in project.review.comments:
        moved = remap_interval_for_replace(
            comment.timeline_start, comment.timeline_end, from_sec, to_sec, new_length
        )
        if from_sec + _EPS < comment.timeline_start < to_sec - _EPS:
            clamped.append(comment.id)
        spans: list[RangeInterval] = []
        for span in comment.timeline_spans:
            span_moved = remap_interval_for_replace(
                span.start, span.end, from_sec, to_sec, new_length
            )
            if span_moved.end is not None and span_moved.end > span_moved.start + _EPS:
                spans.append(RangeInterval(start=span_moved.start, end=span_moved.end))
        mentions = [
            m.model_copy(
                update={
                    "timeline_sec": remap_interval_for_replace(
                        m.timeline_sec, None, from_sec, to_sec, new_length
                    ).start
                }
            )
            for m in comment.time_mentions
        ]
        comments.append(
            comment.model_copy(
                update={
                    "timeline_start": moved.start,
                    "timeline_end": moved.end,
                    "timeline_spans": spans,
                    "time_mentions": mentions,
                }
            )
        )
    project.review.comments = comments
    chapters = project.editorial.chapters
    moved_chapters = [
        remap_interval_for_replace(chapter.time, None, from_sec, to_sec, new_length).start
        for chapter in chapters
    ]
    drop = collapse_shared_seconds(chapters, moved_chapters)
    project.editorial.chapters = [
        chapter.model_copy(update={"time": at})
        for index, (chapter, at) in enumerate(zip(chapters, moved_chapters, strict=True))
        if index not in drop
    ]
    return clamped


def replay_moves(project: EpisodeProject, moves: Sequence[TimelineMove]) -> None:
    """Move everything a time is written on as ``moves`` did, leaving the clips (mutates project).

    For what was added to the project while the moves were made on a copy of it.
    """
    for move in moves:
        if isinstance(move, CutOut):
            remap_review_anchors_for_cuts(
                project,
                list(move.spans),
                collapse=move.collapse,
                sync=False,
                track_ids=move.track_ids,
            )
        elif isinstance(move, Opened):
            shift_review_anchors_for_insert(
                project, move.at, move.duration, sync=False, track_ids=move.track_ids
            )
        else:
            remap_review_anchors_for_replace(project, move.start, move.end, move.new_length)
