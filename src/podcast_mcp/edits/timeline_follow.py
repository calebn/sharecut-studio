"""What still waits and saved social clips keep pointing at their own audio.

A suggested chapter, split, range or cut of one take holds a time on the episode's clock, and
so do a recorded pickup that waits for Accept and a social clip. An edit that ripples moves the audio under it, so it moves too. A
volume change moves with its curve (:mod:`envelope_ripple`), and a held command runs with the
times it was sent with.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from podcast_mcp.edits.interval_remap import (
    end_after_insert,
    moved_by_segment,
    remap_interval_for_cut,
    start_after_insert,
)
from podcast_mcp.edits.placement_spans import placement_span_mapper
from podcast_mcp.edits.range_target import (
    LaneMedia,
    lane_media,
    moved_range,
    restored_range,
    sealed_again,
)
from podcast_mcp.edits.waiting_sessions import pickup_times, placed_pickup
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.editorial import CutSpeech, RangeInterval
from podcast_mcp.models.pending_ops import ChapterProposal
from podcast_mcp.models.session_records import SessionSuggestion
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.util.tracks import dialogue_track_ids

_EPS = 1e-9
_SAME_LENGTH_SEC = 1e-6


@dataclass(frozen=True)
class _Move:
    """Where one edit takes a moment, and a stretch (``None`` when nothing of it is left).

    ``breaks`` are the times, before the edit, where what follows no longer follows, and
    ``replaced`` a stretch that plays something else now.
    """

    point: Callable[[float], float]
    span: Callable[[float, float], tuple[float, float] | None]
    breaks: tuple[float, ...]
    replaced: tuple[float, float] | None = None

    def interval(self, span: RangeInterval) -> RangeInterval | None:
        moved = self.span(span.start, span.end)
        return None if moved is None else RangeInterval(start=moved[0], end=moved[1])

    def changes(self, start: float, end: float) -> bool:
        """Whether the edit changed what plays between the two."""
        if (other := self.replaced) and start < other[1] - _EPS and end > other[0] + _EPS:
            return True
        return self.span(start, end) is None or any(
            start + _EPS < at < end - _EPS for at in self.breaks
        )


def _opened(at: float, duration: float) -> _Move:
    def point(time: float) -> float:
        return max(start_after_insert(time, at, duration), 0.0)

    def span(start: float, end: float) -> tuple[float, float] | None:
        moved = point(start), end_after_insert(start, end, at, duration)
        return moved if moved[1] > moved[0] + _EPS else None

    return _Move(point, span, (at, min(at, at + duration)))


def _in_turn(moves: Sequence[_Move]) -> _Move:
    """``moves`` latest first, each on the clock before all of them."""

    def point(time: float) -> float:
        for move in moves:
            time = move.point(time)
        return time

    def span(start: float, end: float) -> tuple[float, float] | None:
        moved: tuple[float, float] | None = (start, end)
        for move in moves:
            moved = None if moved is None else move.span(*moved)
        return moved

    return _Move(point, span, tuple(at for move in moves for at in move.breaks))


def _cut(cut_start: float, cut_end: float) -> _Move:
    def point(time: float) -> float:
        moved = remap_interval_for_cut(time, None, cut_start, cut_end)
        return cut_start if moved is None else moved.start

    def span(start: float, end: float) -> tuple[float, float] | None:
        moved = remap_interval_for_cut(start, end, cut_start, cut_end)
        return None if moved is None or moved.end is None else (moved.start, moved.end)

    return _Move(point, span, (cut_start, cut_end))


def _carried(start: float, end: float, insert_at: float) -> _Move:
    closed, opened = _cut(start, end), _opened(insert_at, end - start)

    def point(time: float) -> float:
        return moved_by_segment(time, start, end, insert_at)

    def span(left: float, right: float) -> tuple[float, float] | None:
        if left >= start - _EPS and right <= end + _EPS:
            return max(left + insert_at - start, 0.0), right + insert_at - start
        rest = closed.span(left, right)
        return None if rest is None else opened.span(*rest)

    landed = insert_at if insert_at <= start else insert_at + end - start
    return _Move(point, span, (start, end, landed))


def _on_moved_tracks(
    project: EpisodeProject, edit: EditDecision, track_ids: Collection[str]
) -> bool:
    named = edit.track_ids or ([edit.track_id] if edit.track_id else [])
    # A chapter names no track: it belongs to the episode, which moves with its speakers.
    tracks = named or dialogue_track_ids(project) or [track.id for track in project.tracks]
    return bool(tracks) and set(tracks) <= set(track_ids)


def _waits_on_the_clock(edit: EditDecision) -> bool:
    return not (
        edit.applied or edit.envelope_proposal is not None or edit.command_proposal is not None
    )


def _moved_speech(speech: CutSpeech, move: _Move) -> CutSpeech:
    """Move a decision's recorded cut speech (timeline clock) with the decision."""
    spans = [moved for span in speech.spans if (moved := move.interval(span))]
    if not spans:
        return speech
    tracks = []
    for track in speech.tracks:
        words = [
            word.model_copy(update={"timeline_start": at[0], "timeline_end": at[1]})
            for word in track.words
            if (at := move.span(word.timeline_start, word.timeline_end))
        ]
        sounds = [moved for span in track.sound_spans if (moved := move.interval(span))]
        tracks.append(track.model_copy(update={"words": words, "sound_spans": sounds}))
    return speech.model_copy(update={"spans": spans, "tracks": tracks})


def _moved_chapter(chapter: ChapterProposal, move: _Move) -> ChapterProposal:
    time = move.point(chapter.time)
    end = chapter.end
    if end is not None:
        span = move.span(chapter.time, end) if end > chapter.time else None
        end = max(span[1] if span else move.point(end), time)
    return chapter.model_copy(update={"time": time, "end": end})


def _whole(move: _Move, span: RangeInterval) -> RangeInterval | None:
    """Where ``span`` went, unless the edit changed what plays in it."""
    return None if move.changes(span.start, span.end) else move.interval(span)


def _moved_decision(project: EpisodeProject, edit: EditDecision, move: _Move) -> EditDecision:
    update: dict[str, object] = {}
    if (target := edit.exact_range) is not None:
        intervals = [moved for span in target.intervals if (moved := _whole(move, span))]
        if len(intervals) < len(target.intervals):
            return edit
        sealed = moved_range(project, target, intervals)
        if sealed is None:
            return edit
        update = {"exact_range": sealed, "start": intervals[0].start, "end": intervals[-1].end}
    elif edit.chapter_proposal is not None:
        chapter = _moved_chapter(edit.chapter_proposal, move)
        end = chapter.time if chapter.end is None else chapter.end
        update = {"chapter_proposal": chapter, "start": chapter.time, "end": end}
    elif edit.timebase == "timeline":
        start = move.point(edit.start)
        span = move.span(edit.start, edit.end) if edit.end > edit.start else None
        update = {"start": start, "end": max(span[1] if span else move.point(edit.end), start)}
    elif (place := edit.source_timeline_span) is not None:
        if (moved := _whole(move, place)) is None:
            # No one place to move to: it stays, and approval asks to select it again.
            return edit
        update["source_timeline_span"] = moved
    if edit.cut_speech is not None:
        update["cut_speech"] = _moved_speech(edit.cut_speech, move)
    changed = any(getattr(edit, name) != value for name, value in update.items())
    return edit.model_copy(update=update) if changed else edit


def _moved_social_clip(clip: SocialClipCandidate, move: _Move) -> SocialClipCandidate | None:
    """A cut inside a clip shortens it, and one that took all of it takes the clip."""
    moved = move.span(clip.start, clip.end)
    if moved is None:
        return None
    update: dict[str, object] = {"start": moved[0], "end": moved[1]}
    if move.changes(clip.start, clip.end):
        update["exported_path"] = None  # the exported file holds what it was
    return clip.model_copy(update=update)


def _moved_pickup(row: SessionSuggestion, move: _Move) -> SessionSuggestion:
    """A range the edit changed inside keeps its length, so Accept still sees that it changed."""
    start, end = pickup_times(row)
    if start is None:
        return row
    if end is None:
        return placed_pickup(row, move.point(start), None)
    moved = None if move.changes(start, end) else move.span(start, end)
    if moved is None:
        seam = max(move.point(start), 0.0)
        moved = (seam, seam + end - start)
    return placed_pickup(row, *moved)


def _pickup_tracks(row: SessionSuggestion, speakers: Collection[str]) -> set[str]:
    named = {a.track_id for a in (row.anchor, row.end_anchor) if a is not None and a.track_id}
    return named or set(speakers)


def _follow(project: EpisodeProject, move: _Move, track_ids: Collection[str] | None) -> None:
    speakers = dialogue_track_ids(project)
    tracks = speakers if track_ids is None else track_ids
    if project.social.clip_candidates and set(speakers) <= set(tracks):
        moved = (_moved_social_clip(clip, move) for clip in project.social.clip_candidates)
        clips = [clip for clip in moved if clip is not None]
        # A cut's working copy shares this section with the project, so it is replaced whole.
        project.social = project.social.model_copy(update={"clip_candidates": clips})
    if project.editorial.session_suggestions:
        project.editorial.session_suggestions = [
            _moved_pickup(row, move)
            if row.status == "pending" and _pickup_tracks(row, speakers) <= set(tracks)
            else row
            for row in project.editorial.session_suggestions
        ]
    project.editorial.edit_decisions = [
        _moved_decision(project, edit, move)
        if _waits_on_the_clock(edit) and _on_moved_tracks(project, edit, tracks)
        else edit
        for edit in project.editorial.edit_decisions
    ]


def follow_opened_time(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    track_ids: Collection[str] | None = None,
) -> None:
    """Follow a gap opened (or, when negative, closed) at ``at_time``.

    ``track_ids`` are the tracks that rippled, by default every dialogue track. A
    suggestion moves only when all of its tracks did.
    """
    _follow(project, _opened(at_time, duration_sec), track_ids)


def follow_cuts(
    project: EpisodeProject,
    cuts: Iterable[tuple[float, float]],
    track_ids: Collection[str] | None = None,
) -> None:
    """Follow ``cuts``, all on the clock before them; a chapter or split in one waits at the seam."""
    latest_first = sorted(cuts, reverse=True)
    _follow(project, _in_turn([_cut(start, end) for start, end in latest_first]), track_ids)


def follow_move(project: EpisodeProject, start: float, end: float, insert_at: float) -> None:
    """Follow ``[start, end)`` to ``insert_at``, a time on the timeline without it."""
    _follow(project, _carried(start, end, insert_at), None)


def _slid(edit: EditDecision, by: float, update: dict[str, object]) -> EditDecision:
    if edit.cut_speech is not None:
        slide = _Move(lambda time: time + by, lambda start, end: (start + by, end + by), ())
        update["cut_speech"] = _moved_speech(edit.cut_speech, slide)
    return edit.model_copy(update=update)


def _restored(
    project: EpisodeProject, edit: EditDecision, start: float, end: float
) -> EditDecision:
    if (target := edit.exact_range) is not None:
        if moved_range(project, target, target.intervals) is not None:
            return edit
        if (back := restored_range(project, target, start, end)) is None:
            return edit
        first, last = back.intervals[0].start, back.intervals[-1].end
        update = {"exact_range": back, "start": first, "end": last}
        return _slid(edit, first - target.intervals[0].start, update)
    place = edit.source_timeline_span
    if place is None or edit.track_id is None:
        return edit
    spans = placement_span_mapper(project, edit.track_id, edit.source_id)(edit.start, edit.end)
    if len(spans) != 1:
        return edit
    found = RangeInterval(start=float(spans[0][0]), end=float(spans[0][1]))
    whole = abs(found.end - found.start - (edit.end - edit.start)) <= _SAME_LENGTH_SEC
    if not whole or found.start >= end or found.end <= start:
        return edit
    return _slid(edit, found.start - place.start, {"source_timeline_span": found})


def follow_restore(project: EpisodeProject, start: float, end: float) -> None:
    """Point suggestions whose own audio a Restore put back in ``[start, end]`` at it again."""
    project.editorial.edit_decisions = [
        _restored(project, edit, start, end) if _waits_on_the_clock(edit) else edit
        for edit in project.editorial.edit_decisions
    ]


def follow_replace(
    project: EpisodeProject,
    start: float,
    end: float,
    new_length: float,
    track_ids: Collection[str],
) -> None:
    """Follow other audio of ``new_length`` put in place of ``[start, end)``."""
    move = _opened(end, new_length - (end - start))

    def span(left: float, right: float) -> tuple[float, float] | None:
        if left < end - _EPS and abs(right - end) <= _EPS:
            # It ended where the old audio did, so it ends where the new audio does.
            moved = move.point(left), start + new_length
            return moved if moved[1] > moved[0] + _EPS else None
        return move.span(left, right)

    _follow(project, replace(move, span=span, replaced=(start, end)), track_ids)


def waiting_range_media(project: EpisodeProject) -> dict[str, LaneMedia]:
    """What each lane that a waiting range names plays."""
    named = {
        tid
        for edit in project.editorial.edit_decisions
        if edit.exact_range is not None and _waits_on_the_clock(edit)
        for tid in edit.exact_range.track_ids
    }
    return {tid: lane_media(project, tid) for tid in named if project.track_by_id(tid) is not None}


def seal_waiting_ranges(project: EpisodeProject, before: Mapping[str, LaneMedia]) -> None:
    """Seal waiting ranges again after an edit.

    ``before`` is :func:`waiting_range_media` from before it. Every saved edit and every
    pipeline step ends with this (``project/history/session.py``, ``pipeline/runner.py``).
    """
    now = waiting_range_media(project) if before else {}
    if not now:
        return
    project.editorial.edit_decisions = [
        edit.model_copy(update={"exact_range": sealed})
        if (target := edit.exact_range) is not None
        and _waits_on_the_clock(edit)
        and (sealed := sealed_again(project, target, before, now)) is not target
        else edit
        for edit in project.editorial.edit_decisions
    ]


def _movable(project: EpisodeProject, edit: EditDecision, track_ids: Collection[str]) -> bool:
    return (
        not edit.applied
        and edit.timebase == "timeline"
        and edit.exact_range is None
        and _on_moved_tracks(project, edit, track_ids)
    )


def pending_decisions_in_range(
    project: EpisodeProject, from_sec: float, to_sec: float, track_ids: Collection[str]
) -> list[str]:
    """Ids of pending timeline decisions on ``track_ids`` that overlap the inside of the range."""
    found: list[str] = []
    for edit in project.editorial.edit_decisions:
        if not _movable(project, edit, track_ids):
            continue
        if edit.end > edit.start:
            overlaps = edit.start < to_sec - _EPS and edit.end > from_sec + _EPS
        else:
            overlaps = from_sec + _EPS < edit.start < to_sec - _EPS
        if overlaps:
            found.append(edit.id)
    return found
