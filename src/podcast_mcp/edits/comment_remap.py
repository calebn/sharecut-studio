"""Remap timeline-anchored intervals after a ripple cut or an insert.

Used for review comments and chapter markers so absolute timeline times stay
aligned with what guests hear after material is removed or opened.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from operator import itemgetter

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
    Moved,
    Opened,
    Swapped,
    TimelineMove,
)
from podcast_mcp.models import ChapterMarker, EditMode, EpisodeProject, TimelineComment
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.chapter_clock import chapter_second

_EPS = 1e-9


def remap_comments_for_cut(
    comments: list[TimelineComment],
    cut_start: float,
    cut_end: float,
) -> list[TimelineComment]:
    """Move comments with a cut. One whose whole place went, silence too, stays at the seam."""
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


def _move_program(project: EpisodeProject, move: TimelineMove, *, levels: bool = True) -> None:
    from podcast_mcp.edits.program_remap import move_project_program

    move_project_program(project, move, levels=levels)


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
    _move_program(project, CutOut(tuple(cuts), collapse, _named(track_ids)))
    _cut_anchors(project, cuts, collapse, track_ids)
    if sync:
        sync_comment_anchors(project)


@dataclass(slots=True)
class _CutIndex:
    cuts_desc: list[tuple[float, float]]
    disjoint: bool
    starts_asc: list[float]
    ends_asc: list[float]
    prefix_deltas: list[float]


def _build_cut_index(cuts: Sequence[tuple[float, float]]) -> _CutIndex | None:
    cuts_desc = sorted(
        ((float(start), float(end)) for start, end in cuts if end > start),
        key=itemgetter(0),
        reverse=True,
    )
    if not cuts_desc:
        return None
    cuts_asc = cuts_desc[::-1]
    disjoint = cuts_asc[0][0] >= 0.0 and all(
        cuts_asc[i][1] <= cuts_asc[i + 1][0] for i in range(len(cuts_asc) - 1)
    )
    if not disjoint:
        return _CutIndex(cuts_desc, False, [], [], [])
    starts_asc = [start for start, _ in cuts_asc]
    ends_asc = [end for _, end in cuts_asc]
    prefix_deltas = [0.0]
    for start, end in cuts_asc:
        prefix_deltas.append(prefix_deltas[-1] + (end - start))
    return _CutIndex(cuts_desc, True, starts_asc, ends_asc, prefix_deltas)


def _remap_point(time: float, cut_start: float, cut_end: float) -> float | None:
    if time <= cut_start + _EPS:
        return time
    if time >= cut_end - _EPS:
        return max(time - (cut_end - cut_start), 0.0)
    return None


def _comment_bounds(
    tl_start: float,
    tl_end: float | None,
    spans: Sequence[tuple[float, float]],
    m_secs: Sequence[float],
) -> tuple[float, float]:
    lo = tl_start
    hi = tl_start
    if tl_end is not None:
        if tl_end < lo:
            lo = tl_end
        if tl_end > hi:
            hi = tl_end
    for start, end in spans:
        if start < lo:
            lo = start
        if end > hi:
            hi = end
    for sec in m_secs:
        if sec < lo:
            lo = sec
        if sec > hi:
            hi = sec
    return lo, hi


def _apply_cut_to_comment_state(
    tl_start: float,
    tl_end: float | None,
    spans: list[tuple[float, float]],
    m_secs: list[float],
    m_has_anchors: list[bool],
    m_removed: list[bool],
    audio_removed: bool,
    cut_start: float,
    cut_end: float,
) -> tuple[float, float | None, list[tuple[float, float]], bool]:
    for idx, sec in enumerate(m_secs):
        moved = _remap_point(sec, cut_start, cut_end)
        if moved is None:
            if m_has_anchors[idx] or m_removed[idx]:
                m_secs[idx] = max(0.0, cut_start)
                m_removed[idx] = True
        else:
            m_secs[idx] = moved
    remapped = remap_interval_for_cut(tl_start, tl_end, cut_start, cut_end)
    if remapped is None:
        return max(0.0, cut_start), None, [], True
    if spans:
        spans = [
            (span.start, span.end)
            for s, e in spans
            if (span := remap_interval_for_cut(s, e, cut_start, cut_end)) is not None
            and span.end is not None
        ]
    return remapped.start, remapped.end, spans, audio_removed


def _remap_single_comment(comment: TimelineComment, index: _CutIndex) -> TimelineComment:
    tl_start = comment.timeline_start
    tl_end = comment.timeline_end
    spans = [(span.start, span.end) for span in comment.timeline_spans]
    mentions = comment.time_mentions
    m_secs = [mention.timeline_sec for mention in mentions]
    m_has_anchors = [bool(mention.source_anchors) for mention in mentions]
    m_removed = [mention.audio_removed for mention in mentions]
    audio_removed = comment.audio_removed

    min_t, max_t = _comment_bounds(tl_start, tl_end, spans, m_secs)
    if index.disjoint and min_t >= 0.0:
        lo = bisect_right(index.ends_asc, min_t - _EPS)
        hi = bisect_left(index.starts_asc, max_t + _EPS)
        for cut_idx in range(hi - 1, lo - 1, -1):
            tl_start, tl_end, spans, audio_removed = _apply_cut_to_comment_state(
                tl_start,
                tl_end,
                spans,
                m_secs,
                m_has_anchors,
                m_removed,
                audio_removed,
                index.starts_asc[cut_idx],
                index.ends_asc[cut_idx],
            )
        if lo > 0:
            shift = index.prefix_deltas[lo]
            tl_start = max(tl_start - shift, 0.0)
            if tl_end is not None:
                tl_end = tl_end - shift
            if spans:
                spans = [(max(s - shift, 0.0), e - shift) for s, e in spans]
            for idx, sec in enumerate(m_secs):
                m_secs[idx] = max(sec - shift, 0.0)
    else:
        for cut_start, cut_end in index.cuts_desc:
            if min_t >= 0.0 and cut_start >= 0.0 and cut_start >= max_t + _EPS:
                continue
            tl_start, tl_end, spans, audio_removed = _apply_cut_to_comment_state(
                tl_start,
                tl_end,
                spans,
                m_secs,
                m_has_anchors,
                m_removed,
                audio_removed,
                cut_start,
                cut_end,
            )
            min_t, max_t = _comment_bounds(tl_start, tl_end, spans, m_secs)

    spans_changed = len(spans) != len(comment.timeline_spans) or any(
        s != old.start or e != old.end
        for (s, e), old in zip(spans, comment.timeline_spans, strict=True)
    )
    mentions_changed = any(
        m_secs[i] != m.timeline_sec or m_removed[i] != m.audio_removed
        for i, m in enumerate(mentions)
    )
    if (
        tl_start == comment.timeline_start
        and tl_end == comment.timeline_end
        and audio_removed == comment.audio_removed
        and not spans_changed
        and not mentions_changed
    ):
        return comment

    update: dict[str, object] = {
        "timeline_start": tl_start,
        "timeline_end": tl_end,
        "audio_removed": audio_removed,
    }
    if spans_changed:
        update["timeline_spans"] = [RangeInterval(start=s, end=e) for s, e in spans]
    if mentions_changed:
        update["time_mentions"] = [
            m
            if m_secs[i] == m.timeline_sec and m_removed[i] == m.audio_removed
            else m.model_copy(update={"timeline_sec": m_secs[i], "audio_removed": m_removed[i]})
            for i, m in enumerate(mentions)
        ]
    return comment.model_copy(update=update)


def _has_shared_second(fates: Sequence[float | None]) -> bool:
    seen: set[int] = set()
    for at in fates:
        if at is None:
            continue
        sec = chapter_second(at)
        if sec in seen:
            return True
        seen.add(sec)
    return False


def _remap_chapters_for_cuts(
    chapters: list[ChapterMarker],
    index: _CutIndex,
    *,
    collapse: bool,
) -> list[ChapterMarker]:
    if not chapters:
        return chapters
    active = [(idx, ch.time) for idx, ch in enumerate(chapters)]
    for cut_start, cut_end in index.cuts_desc:
        if not active:
            break
        min_t = min(t for _, t in active)
        max_t = max(t for _, t in active)
        if min_t >= 0.0 and cut_start >= 0.0 and cut_start >= max_t + _EPS:
            continue
        if cut_start >= 0.0 and min_t >= 0.0 and cut_end <= min_t - _EPS:
            delta = cut_end - cut_start
            active = [(idx, max(t - delta, 0.0)) for idx, t in active]
            continue
        fates = [_remap_point(t, cut_start, cut_end) for _, t in active]
        if collapse and len(active) >= 2 and _has_shared_second(fates):
            markers = [ChapterMarker.model_construct(time=t, title="") for _, t in active]
            for drop_idx in collapse_shared_seconds(markers, fates):
                fates[drop_idx] = None
        active = [(idx, at) for (idx, _), at in zip(active, fates, strict=True) if at is not None]
    return [
        chapters[idx] if at == chapters[idx].time else chapters[idx].model_copy(update={"time": at})
        for idx, at in active
    ]


def _cut_anchors(
    project: EpisodeProject,
    cuts: list[tuple[float, float]],
    collapse: bool = True,
    track_ids: Collection[str] | None = (),
) -> None:
    index = _build_cut_index(cuts)
    if index is not None:
        project.review.comments = [
            _remap_single_comment(comment, index) for comment in project.review.comments
        ]
        project.editorial.chapters = _remap_chapters_for_cuts(
            project.editorial.chapters, index, collapse=collapse
        )
    follow_cuts(project, cuts, track_ids)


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
    levels: bool = True,
) -> None:
    """Move comments, chapters and waiting suggestions for a gap opened at ``at_time`` (mutates project).

    An interval starting at or after the point moves; one the point falls inside grows.
    ``sync=False`` leaves the last step to a caller that has more to move. ``track_ids``
    are the tracks that rippled (:mod:`timeline_follow`). ``levels=False`` is for a caller that
    has opened the volume curve of b-roll's own sound.
    """
    _move_program(project, Opened(at_time, duration_sec, _named(track_ids)), levels=levels)
    _shift_anchors(project, at_time, duration_sec, track_ids)
    if sync:
        sync_comment_anchors(project)


def _shift_anchors(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    track_ids: Collection[str] | None = (),
) -> None:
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


def move_review_anchors_with_segment(
    project: EpisodeProject, start: float, end: float, insert_at: float
) -> None:
    """Follow ``[start, end)`` to ``insert_at``, a time on the timeline without it (mutates project).

    A chapter in the segment moves with it, and so does a comment, a waiting suggestion, a camera
    shot or an overlay on the picture.
    """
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
    _move_program(project, Moved(start, end, insert_at))
    # What follows the audio itself goes in one step below, not through these two.
    _cut_anchors(project, [(start, end)])
    _shift_anchors(project, insert_at, end - start)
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
    _move_program(project, Swapped(from_sec, to_sec, new_length))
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
