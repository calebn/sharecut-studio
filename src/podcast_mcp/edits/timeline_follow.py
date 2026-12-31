"""What still waits and saved social clips keep pointing at their own audio.

A suggested chapter, split, range or cut of one take holds a time on the episode's clock, and
so do a recorded pickup that waits for Accept and a social clip. An edit that ripples moves the audio under it, so it moves too. A
volume change moves with its curve (:mod:`envelope_ripple`), and a held command is taken along when
it is shown and approved (``project/history/held_times.py``).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Collection, Iterable, Mapping

from podcast_mcp.edits import move_places
from podcast_mcp.edits.move_places import Chain, Move, Place
from podcast_mcp.edits.placement_spans import placement_span_mapper
from podcast_mcp.edits.range_target import (
    LaneMedia,
    lane_media,
    moved_range,
    restored_range,
    sealed_again,
)
from podcast_mcp.edits.timeline_moves import CutOut, TimelineMove
from podcast_mcp.edits.waiting_sessions import pickup_times, placed_pickup
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.editorial import CutSpeech, RangeInterval
from podcast_mcp.models.pending_ops import ChapterProposal
from podcast_mcp.models.session_records import SessionSuggestion
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.util.tracks import dialogue_track_ids

_EPS = 1e-9
_SAME_LENGTH_SEC = 1e-6


def _interval(place: Place, span: RangeInterval) -> RangeInterval | None:
    moved = place.span(span.start, span.end)
    return None if moved is None else RangeInterval(start=moved[0], end=moved[1])


def _on_moved_tracks(
    project: EpisodeProject, track_ids: Collection[str]
) -> Callable[[EditDecision], bool]:
    """Whether a decision's tracks all moved, with ``track_ids`` and the default tracks made once."""
    moved = set(track_ids)
    fallback: list[str] | None = None

    def on_moved(edit: EditDecision) -> bool:
        nonlocal fallback
        named = edit.track_ids or ([edit.track_id] if edit.track_id else [])
        if named:
            return set(named) <= moved
        if fallback is None:
            # A chapter names no track: it belongs to the episode, which moves with its speakers.
            fallback = dialogue_track_ids(project) or [track.id for track in project.tracks]
        return bool(fallback) and set(fallback) <= moved

    return on_moved


def _has_clock_fields(edit: EditDecision) -> bool:
    """Whether ``_moved_decision`` has a time of ``edit`` to move; any other edit comes back as is."""
    return (
        edit.timebase == "timeline"
        or edit.exact_range is not None
        or edit.chapter_proposal is not None
        or edit.source_timeline_span is not None
        or edit.cut_speech is not None
    )


def _waits_on_the_clock(edit: EditDecision) -> bool:
    return not (
        edit.applied or edit.envelope_proposal is not None or edit.command_proposal is not None
    )


def _moved_speech(speech: CutSpeech, move: Place) -> CutSpeech:
    """Move a decision's recorded cut speech (timeline clock) with the decision."""
    spans = [moved for span in speech.spans if (moved := _interval(move, span))]
    if not spans:
        return speech
    tracks = []
    for track in speech.tracks:
        words = [
            word.model_copy(update={"timeline_start": at[0], "timeline_end": at[1]})
            for word in track.words
            if (at := move.span(word.timeline_start, word.timeline_end))
        ]
        sounds = [moved for span in track.sound_spans if (moved := _interval(move, span))]
        tracks.append(track.model_copy(update={"words": words, "sound_spans": sounds}))
    return speech.model_copy(update={"spans": spans, "tracks": tracks})


def _moved_chapter(chapter: ChapterProposal, move: Place) -> ChapterProposal:
    time = move.point(chapter.time)
    end = chapter.end
    if end is not None:
        span = move.span(chapter.time, end) if end > chapter.time else None
        end = max(span[1] if span else move.point(end), time)
    return chapter.model_copy(update={"time": time, "end": end})


def _whole(move: Place, span: RangeInterval) -> RangeInterval | None:
    """Where ``span`` went, unless the edit changed what plays in it."""
    return None if move.changes(span.start, span.end) else _interval(move, span)


def _moved_decision(project: EpisodeProject, edit: EditDecision, move: Place) -> EditDecision:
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


def _moved_social_clip(clip: SocialClipCandidate, move: Place) -> SocialClipCandidate | None:
    """A cut inside a clip shortens it, and one that took all of it takes the clip."""
    moved = move.span(clip.start, clip.end)
    if moved is None:
        return None
    update: dict[str, object] = {"start": moved[0], "end": moved[1]}
    if move.changes(clip.start, clip.end):
        update["exported_path"] = None  # the exported file holds what it was
    return clip.model_copy(update=update)


def _moved_pickup(row: SessionSuggestion, move: Place) -> SessionSuggestion:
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


def _pickup_tracks(row: SessionSuggestion, speakers: set[str]) -> set[str]:
    named = {a.track_id for a in (row.anchor, row.end_anchor) if a is not None and a.track_id}
    return named or speakers


def _follow(
    project: EpisodeProject,
    move: Place,
    track_ids: Collection[str] | None,
    social: Place | None = None,
) -> None:
    """``social`` says where social clips go, when that is not where everything else does."""
    speakers = dialogue_track_ids(project)
    tracks = speakers if track_ids is None else track_ids
    speakers_set, tracks_set = set(speakers), set(tracks)
    if project.social.clip_candidates and speakers_set <= tracks_set:
        moved = (
            _moved_social_clip(clip, social or move) for clip in project.social.clip_candidates
        )
        clips = [clip for clip in moved if clip is not None]
        # A cut's working copy shares this section with the project, so it is replaced whole.
        project.social = project.social.model_copy(update={"clip_candidates": clips})
    if project.editorial.session_suggestions:
        project.editorial.session_suggestions = [
            _moved_pickup(row, move)
            if row.status == "pending" and _pickup_tracks(row, speakers_set) <= tracks_set
            else row
            for row in project.editorial.session_suggestions
        ]
    on_moved = _on_moved_tracks(project, tracks_set)
    project.editorial.edit_decisions = [
        _moved_decision(project, edit, move)
        if _has_clock_fields(edit) and _waits_on_the_clock(edit) and on_moved(edit)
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
    _follow(project, move_places.opened(at_time, duration_sec), track_ids)


def follow_cuts(
    project: EpisodeProject,
    cuts: Iterable[tuple[float, float]],
    track_ids: Collection[str] | None = None,
) -> None:
    """Follow ``cuts``, all on the clock before them; a chapter or split in one waits at the seam."""
    _follow(project, Chain([CutOut(tuple(cuts))]), track_ids)


def follow_move(project: EpisodeProject, start: float, end: float, insert_at: float) -> None:
    """Follow ``[start, end)`` to ``insert_at``, a time on the timeline without it."""
    clips = move_places.longer_part(start, end, insert_at)
    _follow(project, move_places.carried(start, end, insert_at), None, clips)


def follow_moves(
    project: EpisodeProject,
    decisions: Iterable[EditDecision],
    moves: Iterable[tuple[tuple[str, ...], TimelineMove]],
) -> list[EditDecision]:
    """``decisions`` after ``moves``, each with the tracks it took along, in one pass over them.

    ``project`` has the clips from after the moves, for the suggestions on an exact range.
    """
    after = list(decisions)
    for tracks, group in itertools.groupby(moves, key=lambda move: move[0]):
        chain = Chain([move for _, move in group])
        on_moved = _on_moved_tracks(project, tracks)
        after = [
            _moved_decision(project, edit, chain)
            if _has_clock_fields(edit) and _waits_on_the_clock(edit) and on_moved(edit)
            else edit
            for edit in after
        ]
    return after


def _slid(edit: EditDecision, by: float, update: dict[str, object]) -> EditDecision:
    if edit.cut_speech is not None:
        slide = Move(lambda time: time + by, lambda start, end: (start + by, end + by), ())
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
    _follow(project, move_places.replaced(start, end, new_length), track_ids)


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


def _movable(edit: EditDecision, on_moved: Callable[[EditDecision], bool]) -> bool:
    return (
        not edit.applied
        and edit.timebase == "timeline"
        and edit.exact_range is None
        and on_moved(edit)
    )


def pending_decisions_in_range(
    project: EpisodeProject, from_sec: float, to_sec: float, track_ids: Collection[str]
) -> list[str]:
    """Ids of pending timeline decisions on ``track_ids`` that overlap the inside of the range."""
    found: list[str] = []
    on_moved = _on_moved_tracks(project, track_ids)
    for edit in project.editorial.edit_decisions:
        if not _movable(edit, on_moved):
            continue
        if edit.end > edit.start:
            overlaps = edit.start < to_sec - _EPS and edit.end > from_sec + _EPS
        else:
            overlaps = from_sec + _EPS < edit.start < to_sec - _EPS
        if overlaps:
            found.append(edit.id)
    return found
