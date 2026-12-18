"""Remap timeline-anchored intervals after a ripple cut or an insert.

Used for review comments and chapter markers so absolute timeline times stay
aligned with what guests hear after material is removed or opened.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.comment_time_mentions import remap_removed_mentions_for_cut
from podcast_mcp.engines.envelope_fades import shift_fade_point_id
from podcast_mcp.models import (
    ChapterMarker,
    EditDecision,
    EnvelopePoint,
    EpisodeProject,
    TimelineComment,
)
from podcast_mcp.models.episode import CutSpeech, RangeInterval

_EPS = 1e-9


@dataclass(frozen=True)
class RemappedInterval:
    """Result of remapping one [start, end] against a cut. None return = dropped."""

    start: float
    end: float | None


def remap_interval_for_cut(
    start: float,
    end: float | None,
    cut_start: float,
    cut_end: float,
) -> RemappedInterval | None:
    """Shift/clamp/drop an interval when ``[cut_start, cut_end)`` is removed.

    - Fully before the cut: unchanged
    - Fully inside the cut: dropped
    - Fully after the cut: subtract delta
    - Overlapping: clamp to surviving material; drop if zero-length
    """
    if cut_end <= cut_start:
        return RemappedInterval(start=start, end=end)

    delta = cut_end - cut_start
    if end is None:
        span_end = start
        if span_end <= cut_start + _EPS:
            return RemappedInterval(start=start, end=end)
        if start >= cut_end - _EPS:
            return RemappedInterval(start=start - delta, end=None)
        return None

    span_end = end
    if span_end <= cut_start + _EPS:
        return RemappedInterval(start=start, end=end)

    if start >= cut_end - _EPS:
        return RemappedInterval(start=start - delta, end=end - delta)

    if start >= cut_start - _EPS and span_end <= cut_end + _EPS:
        return None

    new_start = start if start < cut_start else cut_start
    new_end = cut_start if end <= cut_end else end - delta
    if new_end <= new_start + _EPS:
        return None
    return RemappedInterval(start=new_start, end=new_end)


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


def remap_review_anchors_for_cuts(
    project: EpisodeProject,
    cuts: list[tuple[float, float]],
    *,
    collapse: bool = True,
) -> None:
    """Apply successive cut remaps to comments and chapters (mutates project).

    Cuts are absolute times on the pre-batch timeline. Apply right-to-left so
    each cut's coordinates remain valid after later (higher) cuts are applied.
    """
    if not cuts:
        sync_comment_anchors(project)
        return
    from podcast_mcp.edits.program_remap import remap_project_program_for_cuts

    remap_project_program_for_cuts(project, cuts)
    comments = list(project.review.comments)
    chapters = list(project.editorial.chapters)
    for cut_start, cut_end in sorted(cuts, key=lambda r: r[0], reverse=True):
        comments = remap_comments_for_cut(comments, cut_start, cut_end)
        chapters = remap_chapters_for_cut(chapters, cut_start, cut_end, collapse=collapse)
    project.review.comments = comments
    project.editorial.chapters = chapters
    sync_comment_anchors(project)


def _after_close(value: float, at_time: float, duration_sec: float) -> float:
    """Where a time goes when ``[at_time + duration_sec, at_time)`` is taken out (``duration_sec < 0``).

    Inside the removed span it clamps to the seam, as a cut-remap does for a surviving edge.
    """
    cut_start = at_time + duration_sec
    if value <= cut_start + _EPS:
        return value
    if value >= at_time - _EPS:
        return value + duration_sec
    return cut_start


def start_after_insert(start: float, at_time: float, duration_sec: float) -> float:
    """A negative ``duration_sec`` closes the span ending at ``at_time`` and clamps to its seam."""
    if duration_sec < 0:
        return _after_close(start, at_time, duration_sec)
    return start + duration_sec if start >= at_time - _EPS else start


def end_after_insert(start: float, end: float, at_time: float, duration_sec: float) -> float:
    """Like :func:`start_after_insert` for an interval end, so the end never lands before the start."""
    if duration_sec < 0:
        return _after_close(end, at_time, duration_sec)
    moved = start >= at_time - _EPS or end > at_time + _EPS
    return end + duration_sec if moved else end


def _shifted_range(
    span: RangeInterval, at_time: float, duration_sec: float
) -> RangeInterval | None:
    start = start_after_insert(span.start, at_time, duration_sec)
    end = end_after_insert(span.start, span.end, at_time, duration_sec)
    return RangeInterval(start=start, end=end) if end > start + _EPS else None


def _shifted_cut_speech(speech: CutSpeech, at_time: float, duration_sec: float) -> CutSpeech:
    """Move a decision's recorded cut speech (timeline clock) with the decision."""
    spans = [r for s in speech.spans if (r := _shifted_range(s, at_time, duration_sec))]
    if not spans:
        return speech
    tracks = [
        track.model_copy(
            update={
                "words": [
                    word.model_copy(
                        update={
                            "timeline_start": start_after_insert(
                                word.timeline_start, at_time, duration_sec
                            ),
                            "timeline_end": end_after_insert(
                                word.timeline_start, word.timeline_end, at_time, duration_sec
                            ),
                        }
                    )
                    for word in track.words
                ],
                "sound_spans": [
                    r for s in track.sound_spans if (r := _shifted_range(s, at_time, duration_sec))
                ],
            }
        )
        for track in speech.tracks
    ]
    return speech.model_copy(update={"spans": spans, "tracks": tracks})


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
) -> None:
    """Move comments (with their spans) and chapters for a gap opened at ``at_time`` (mutates project).

    An interval starting at or after the point moves; one the point falls inside grows.
    """
    from podcast_mcp.edits.program_remap import shift_project_program_for_insert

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
    sync_comment_anchors(project)


def _decision_tracks_match(
    project: EpisodeProject, edit: EditDecision, track_ids: set[str]
) -> bool:
    edit_tracks = set(edit.track_ids or ([edit.track_id] if edit.track_id else []))
    if not edit_tracks:
        all_tracks = {track.id for track in project.tracks}
        return bool(all_tracks) and all_tracks <= track_ids
    return edit_tracks <= track_ids


def _shift_envelope_points_for_insert(
    points: list[EnvelopePoint], at_time: float, duration_sec: float
) -> list[EnvelopePoint]:
    out: list[EnvelopePoint] = []
    for point in points:
        new_time = max(start_after_insert(point.time, at_time, duration_sec), 0.0)
        new_id = shift_fade_point_id(point.id, point.time, new_time, point.value)
        out.append(point.model_copy(update={"id": new_id, "time": new_time}))
    return out


def _shift_envelope_points_for_replace(
    points: list[EnvelopePoint], to_sec: float, delta: float
) -> list[EnvelopePoint]:
    out: list[EnvelopePoint] = []
    for point in points:
        if point.time < to_sec - _EPS:
            out.append(point)
            continue
        new_time = max(point.time + delta, 0.0)
        new_id = shift_fade_point_id(point.id, point.time, new_time, point.value)
        out.append(point.model_copy(update={"id": new_id, "time": new_time}))
    return out


def shift_pending_decisions_for_insert(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    track_ids: set[str],
) -> None:
    """Move pending timeline-timebase edit decisions for a gap opened on ``track_ids`` (mutates project).

    Only decisions whose tracks are all among them move (episode-wide markers move only when
    every project track moves); an interval starting at or after the point moves and one the
    point falls inside grows. A source-timebase decision follows its clips, but its
    ``source_timeline_span`` witness (a timeline-clock placement check) moves with them; a
    recorded ``cut_speech`` moves with either kind. Exact ranges are re-checked at approval,
    and applied records stay.
    """
    project.editorial.edit_decisions = [
        _shifted_decision(edit, at_time, duration_sec)
        if _decision_tracks_match(project, edit, track_ids)
        else edit
        for edit in project.editorial.edit_decisions
    ]


def _shifted_decision(edit: EditDecision, at_time: float, duration_sec: float) -> EditDecision:
    if edit.applied or edit.exact_range is not None:
        return edit
    update: dict[str, object] = {}
    if edit.timebase == "timeline":
        new_start = max(start_after_insert(edit.start, at_time, duration_sec), 0.0)
        raw_end = (
            end_after_insert(edit.start, edit.end, at_time, duration_sec)
            if edit.end > edit.start
            else start_after_insert(edit.end, at_time, duration_sec)
        )
        update["start"] = new_start
        update["end"] = max(raw_end, new_start)
        if edit.chapter_proposal is not None:
            chapter = edit.chapter_proposal
            prop_time = max(start_after_insert(chapter.time, at_time, duration_sec), 0.0)
            if chapter.end is not None:
                raw_prop_end = (
                    end_after_insert(chapter.time, chapter.end, at_time, duration_sec)
                    if chapter.end > chapter.time
                    else start_after_insert(chapter.end, at_time, duration_sec)
                )
                prop_end: float | None = max(raw_prop_end, prop_time)
            else:
                prop_end = None
            update["chapter_proposal"] = chapter.model_copy(
                update={"time": prop_time, "end": prop_end}
            )
            update["start"] = prop_time
            update["end"] = prop_end if prop_end is not None else prop_time
        if edit.envelope_proposal is not None:
            env = edit.envelope_proposal
            shifted_pts = _shift_envelope_points_for_insert(env.points, at_time, duration_sec)
            env_update: dict[str, object] = {"points": shifted_pts}
            if env.expected_points is not None:
                env_update["expected_points"] = _shift_envelope_points_for_insert(
                    env.expected_points, at_time, duration_sec
                )
            update["envelope_proposal"] = env.model_copy(update=env_update)
            if shifted_pts:
                update["start"] = min(pt.time for pt in shifted_pts)
                update["end"] = max(pt.time for pt in shifted_pts)
        if (duck := edit.ducking_proposal) is not None and duck.expected_points is not None:
            update["ducking_proposal"] = duck.model_copy(
                update={
                    "expected_points": _shift_envelope_points_for_insert(
                        duck.expected_points, at_time, duration_sec
                    )
                }
            )
    elif edit.source_timeline_span is not None:
        witness = _shifted_range(edit.source_timeline_span, at_time, duration_sec)
        if witness is not None:
            update["source_timeline_span"] = witness
    if edit.cut_speech is not None:
        update["cut_speech"] = _shifted_cut_speech(edit.cut_speech, at_time, duration_sec)
    return edit.model_copy(update=update) if update else edit


def remap_interval_for_replace(
    start: float,
    end: float | None,
    from_sec: float,
    to_sec: float,
    new_length: float,
) -> RemappedInterval:
    """Where an interval goes when ``[from_sec, to_sec)`` is replaced by ``new_length`` of audio.

    Nothing is dropped. At or before ``from_sec`` stays; at or after ``to_sec`` moves by the
    length difference. Inside, a point goes to ``from_sec`` and an interval that covers the
    whole range becomes the new audio's span. An interval that starts before the range and
    ends inside it ends at ``from_sec``; one that starts inside and ends after starts where
    the new audio ends.
    """
    delta = new_length - (to_sec - from_sec)
    if end is None or end <= start:
        if start <= from_sec + _EPS:
            return RemappedInterval(start=start, end=end)
        if start >= to_sec - _EPS:
            return RemappedInterval(start=start + delta, end=end)
        return RemappedInterval(start=from_sec, end=end)
    if end <= from_sec + _EPS:
        return RemappedInterval(start=start, end=end)
    if start >= to_sec - _EPS:
        return RemappedInterval(start=start + delta, end=end + delta)
    if start < from_sec - _EPS:
        return RemappedInterval(start=start, end=end + delta if end >= to_sec - _EPS else from_sec)
    if end >= to_sec - _EPS:
        if start <= from_sec + _EPS:
            return RemappedInterval(start=from_sec, end=end + delta)
        if end <= to_sec + _EPS:
            return RemappedInterval(start=from_sec, end=from_sec + new_length)
        return RemappedInterval(start=from_sec + new_length, end=end + delta)
    return RemappedInterval(start=from_sec, end=None)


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


def _movable_decision(project: EpisodeProject, edit: EditDecision, track_ids: set[str]) -> bool:
    return (
        not edit.applied
        and edit.timebase == "timeline"
        and edit.exact_range is None
        and _decision_tracks_match(project, edit, track_ids)
    )


def pending_decisions_in_range(
    project: EpisodeProject, from_sec: float, to_sec: float, track_ids: set[str]
) -> list[str]:
    """Ids of pending timeline decisions on ``track_ids`` that overlap the inside of the range."""
    found: list[str] = []
    for edit in project.editorial.edit_decisions:
        if not _movable_decision(project, edit, track_ids):
            continue
        if edit.end > edit.start:
            overlaps = edit.start < to_sec - _EPS and edit.end > from_sec + _EPS
        else:
            overlaps = from_sec + _EPS < edit.start < to_sec - _EPS
        if overlaps:
            found.append(edit.id)
    return found


def _shifted_decision_for_replace(
    project: EpisodeProject, edit: EditDecision, to_sec: float, delta: float, track_ids: set[str]
) -> EditDecision:
    if not _movable_decision(project, edit, track_ids):
        return edit
    if edit.start >= to_sec - _EPS:
        new_start = max(edit.start + delta, 0.0)
        new_end = max(edit.end + delta, new_start)
        update: dict[str, object] = {"start": new_start, "end": new_end}
        if edit.chapter_proposal is not None:
            chapter = edit.chapter_proposal
            prop_time = max(chapter.time + delta, 0.0)
            prop_end = max(chapter.end + delta, prop_time) if chapter.end is not None else None
            update["chapter_proposal"] = chapter.model_copy(
                update={"time": prop_time, "end": prop_end}
            )
            update["start"] = prop_time
            update["end"] = prop_end if prop_end is not None else prop_time
        if edit.envelope_proposal is not None:
            env = edit.envelope_proposal
            shifted_pts = _shift_envelope_points_for_replace(env.points, to_sec, delta)
            env_update: dict[str, object] = {"points": shifted_pts}
            if env.expected_points is not None:
                env_update["expected_points"] = _shift_envelope_points_for_replace(
                    env.expected_points, to_sec, delta
                )
            update["envelope_proposal"] = env.model_copy(update=env_update)
            if shifted_pts:
                update["start"] = min(pt.time for pt in shifted_pts)
                update["end"] = max(pt.time for pt in shifted_pts)
        if (duck := edit.ducking_proposal) is not None and duck.expected_points is not None:
            update["ducking_proposal"] = duck.model_copy(
                update={
                    "expected_points": _shift_envelope_points_for_replace(
                        duck.expected_points, to_sec, delta
                    )
                }
            )
        return edit.model_copy(update=update)

    update = {}
    if edit.envelope_proposal is not None:
        env = edit.envelope_proposal
        shifted_pts = _shift_envelope_points_for_replace(env.points, to_sec, delta)
        shifted_exp = (
            _shift_envelope_points_for_replace(env.expected_points, to_sec, delta)
            if env.expected_points is not None
            else None
        )
        if (
            shifted_pts != env.points
            or shifted_exp != env.expected_points
            or edit.end >= to_sec - _EPS
        ):
            env_update = {"points": shifted_pts}
            if shifted_exp is not None:
                env_update["expected_points"] = shifted_exp
            update["envelope_proposal"] = env.model_copy(update=env_update)
            if shifted_pts:
                update["start"] = min(pt.time for pt in shifted_pts)
                update["end"] = max(pt.time for pt in shifted_pts)
            else:
                update["end"] = max(edit.end + delta, edit.start)
    if edit.ducking_proposal is not None:
        duck = edit.ducking_proposal
        shifted_exp = (
            _shift_envelope_points_for_replace(duck.expected_points, to_sec, delta)
            if duck.expected_points is not None
            else None
        )
        if shifted_exp != duck.expected_points or edit.end >= to_sec - _EPS:
            if shifted_exp is not None:
                update["ducking_proposal"] = duck.model_copy(
                    update={"expected_points": shifted_exp}
                )
            if edit.end >= to_sec - _EPS:
                update["end"] = max(edit.end + delta, edit.start)
    return edit.model_copy(update=update) if update else edit


def shift_pending_decisions_for_replace(
    project: EpisodeProject, to_sec: float, delta: float, track_ids: set[str]
) -> None:
    """Move pending timeline decisions on ``track_ids`` that start at or after ``to_sec`` by ``delta``."""
    project.editorial.edit_decisions = [
        _shifted_decision_for_replace(project, edit, to_sec, delta, track_ids)
        for edit in project.editorial.edit_decisions
    ]
