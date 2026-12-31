"""Putting what a pipeline step made into the project, with what others changed meanwhile.

A step works on a copy, for minutes. What was added to the project in that time has the times from
before the step's cuts, so it moves with them and ends up as if it had been there when the step
began. Where that can't be done, the step's result is not used and the run stops.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from typing import Any

from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.decisions import retire_unplayed_pending
from podcast_mcp.edits.envelope_ripple import curve_tracks
from podcast_mcp.edits.move_replay import (
    Additions,
    add_to_restore,
    moved_tracks,
    replay_moves,
    replayable,
)
from podcast_mcp.edits.overlay_sound import OverlaySounds, follow_overlay_sounds
from podcast_mcp.edits.program_direct import redirect_after_moves
from podcast_mcp.edits.timeline_follow import (
    follow_moves,
    seal_waiting_ranges,
    waiting_range_media,
)
from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove
from podcast_mcp.engines.clips_ops import update_timeline_duration
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.models import EpisodeProject, Transcript
from podcast_mcp.models.transcript import TranscriptKey
from podcast_mcp.pipeline.run_dependencies import changed_project_facets, step_input_facets
from podcast_mcp.project.merge import (
    HISTORY_LINEAGE_CONFLICT,
    ProjectMergeConflict,
    adopt_project_state,
    history_has_base_id,
    history_moved_by_undo_or_redo,
    merged_project,
    project_merge_data,
)
from podcast_mcp.util.tracks import dialogue_track_ids

#: Where a clip is and what it plays. A step's cuts change these, and everything on the clock
#: with them.
_PLACED = ("timeline_start", "source_start", "source_end", "source_id", "timing")


def _check_history_dependency(
    base: dict[str, Any],
    theirs: dict[str, Any],
    step_name: str | None,
) -> None:
    base_history = base.get("history") or {}
    their_history = theirs.get("history") or {}
    if not history_has_base_id(base_history, their_history):
        raise ProjectMergeConflict([HISTORY_LINEAGE_CONFLICT])
    if (
        step_name is not None
        and history_moved_by_undo_or_redo(base_history, their_history)
        and (changed_project_facets(base, theirs) & step_input_facets(step_name))
    ):
        raise ProjectMergeConflict([HISTORY_LINEAGE_CONFLICT])


def publish_step(
    project: EpisodeProject,
    base: dict[str, Any],
    work: EpisodeProject,
    moves: Sequence[TimelineMove],
    *,
    step_name: str | None = None,
) -> None:
    """Put a step's changes since ``base`` into ``project``; the caller holds its state lock.

    ``moves`` are the step's cuts. Raises ``ProjectMergeConflict``, with ``project`` as it was,
    for what the two changed differently, for what can't be moved, and for a concurrent
    undo/redo that changed an input facet of ``step_name`` or lost the base history entry.
    """
    theirs = project_merge_data(project)
    if theirs != base:
        _check_history_dependency(base, theirs, step_name)
    if not moves:
        if theirs == base:
            adopt_project_state(project, work)
        else:
            adopted = merged_project(base, project_merge_data(work), theirs)
            adopt_project_state(project, adopted, keeps_source=False)
        return
    sounds = OverlaySounds.of(project)
    if theirs == base:
        adopt_project_state(project, work)
    else:
        combined = _combined(project, base, theirs, work, moves)
        adopt_project_state(project, combined, keeps_source=False)
    retire_unplayed_pending(project)
    follow_overlay_sounds(project, sounds)
    redirect_after_moves(project, moves)


def _combined(
    project: EpisodeProject,
    base: dict[str, Any],
    theirs: dict[str, Any],
    work: EpisodeProject,
    moves: Sequence[TimelineMove],
) -> EpisodeProject:
    before = EpisodeProject.model_validate(base)
    plain = replayable(moves)
    if plain is None:
        raise ProjectMergeConflict(["timeline.clips"])
    _refuse_moved_clips(before, work, project, plain)
    _refuse_changed_clips(before, work, project)
    _refuse_rejected_suggestions(before, work, project)
    additions = Additions.between(base, theirs)
    speakers = dialogue_track_ids(before)
    was, now = (replay_moves(side, plain, additions, speakers) for side in (before, project))
    _refuse_redrawn_curves(was.project, work, additions)
    sides = [project_merge_data(side) for side in (was.project, now.project)]
    # How long the show is follows from its clips, so it is no conflict.
    sides[1]["timeline"]["duration_sec"] = sides[0]["timeline"]["duration_sec"]
    made = project_merge_data(work)
    # A suggestion that someone took out goes, whatever the cuts did to it.
    waiting = {edit.id for edit in project.edit_decisions}
    gone = {edit.id for edit in before.edit_decisions} - waiting
    for side in (sides[0], made):
        rows = side["editorial"]["edit_decisions"]
        side["editorial"]["edit_decisions"] = [row for row in rows if row["id"] not in gone]
    merged = merged_project(sides[0], made, sides[1])
    update_timeline_duration(merged)
    archive_unplayed_words(merged, _new_words(before, project, _rippled(before, plain)))
    _move_new_ranges(merged, before, project, plain)
    done = {record.id for record in before.editorial.edit_log}
    records = [record for record in merged.editorial.edit_log if record.id not in done]
    add_to_restore(records, was.cuts, now.cuts, project)
    sync_comment_anchors(merged)
    return merged


def _rippled(project: EpisodeProject, moves: Iterable[CutOut | Opened]) -> set[str]:
    speakers = dialogue_track_ids(project)
    return {tid for move in moves for tid in (move.track_ids or speakers)}


def _lane(project: EpisodeProject, track_id: str) -> dict[str, tuple[object, ...]]:
    """Where the clips of a track are; a track without any plays its recording from the start."""
    placed: dict[str, tuple[object, ...]] = {
        c.id: tuple(getattr(c, name) for name in _PLACED)
        for c in project.clips
        if c.track_id == track_id
    }
    track = project.track_by_id(track_id)
    if not placed and track is not None and track.media is not None and not track.timeline_empty:
        return {"": (track.media.path,)}
    return placed


def _refuse_moved_clips(
    before: EpisodeProject,
    made: EpisodeProject,
    theirs: EpisodeProject,
    moves: Sequence[CutOut | Opened],
) -> None:
    """Stop for sound that was put, moved or taken away on a track that the step cut.

    A new speaker's words may be under the cuts, which nobody checked them against, and two cuts
    give a track new clips each, which a merge by id would lay over one another.
    """
    spoke, speak = set(dialogue_track_ids(before)), set(dialogue_track_ids(theirs))
    cut = _rippled(before, moves) | speak
    paths = []
    for lane in sorted({track.id for side in (before, theirs) for track in side.tracks}):
        old, new = _lane(before, lane), _lane(theirs, lane)
        if old != new and (lane in cut or _lane(made, lane) != old):
            there = before.track_by_id(lane) is not None and theirs.track_by_id(lane) is not None
            paths.append(f"timeline.clips[{lane}]" if there else f"timeline.tracks[{lane}]")
        elif new and (lane in spoke) != (lane in speak):
            paths.append(f"timeline.tracks[{lane}].role")
    if paths:
        raise ProjectMergeConflict(paths)


def _refuse_changed_clips(
    before: EpisodeProject, made: EpisodeProject, theirs: EpisodeProject
) -> None:
    """Stop for a clip whose volume, fades or mutes changed and that the step cut in pieces."""
    then, cut = ({clip.id: clip for clip in side.clips} for side in (before, made))
    paths = []
    for clip in theirs.clips:
        old, now = then.get(clip.id), cut.get(clip.id)
        if old is None or old == clip:
            continue
        if now is None or (now.source_start, now.source_end) != (old.source_start, old.source_end):
            changed = (n for n in type(clip).model_fields if getattr(old, n) != getattr(clip, n))
            paths += [f"timeline.clips[{clip.id}].{name}" for name in changed]
    if paths:
        raise ProjectMergeConflict(paths)


def _refuse_rejected_suggestions(
    before: EpisodeProject, made: EpisodeProject, theirs: EpisodeProject
) -> None:
    """Stop when the step made a cut that someone took out of the suggestions meanwhile."""
    done = {record.id for record in before.editorial.edit_log}
    applied = {
        edit_id
        for record in made.editorial.edit_log
        if record.id not in done
        for edit_id in record.decision_ids
    }
    waited, waits = ({edit.id for edit in side.edit_decisions} for side in (before, theirs))
    if gone := (applied & waited) - waits:
        raise ProjectMergeConflict([f"editorial.edit_decisions[{i}]" for i in sorted(gone)])


def _refuse_redrawn_curves(
    moved: EpisodeProject, made: EpisodeProject, additions: Additions
) -> None:
    """Stop for a volume curve that someone changed and the step did more to than cut it.

    ``moved`` is the project from before the step after the step's cuts.
    """

    def saved(project: EpisodeProject) -> dict[tuple[str, str], object]:
        rows = project.mix.automation_envelopes
        return {(env.track_id, env.parameter): env for env in rows}

    def waiting(project: EpisodeProject) -> dict[str, object]:
        return {
            edit.id: (edit.envelope_proposal, edit.ducking_proposal)
            for edit in project.edit_decisions
            if edit.id in additions.ids["decisions"] and curve_tracks(edit)
        }

    was, now = saved(moved), saved(made)
    paths = [
        f"mix.automation_envelopes[{'/'.join(key)}]"
        for key in sorted(additions.curves)
        if was.get(key) != now.get(key)
    ]
    held = waiting(made)
    paths += [
        f"editorial.edit_decisions[{edit_id}]"
        for edit_id, curve in waiting(moved).items()
        if edit_id in held and held[edit_id] != curve
    ]
    if paths:
        raise ProjectMergeConflict(paths)


def _new_words(
    before: EpisodeProject, theirs: EpisodeProject, lanes: Collection[str]
) -> list[TranscriptKey]:
    """The transcripts of ``lanes`` with words that the step did not have, or had elsewhere."""

    def times(transcript: Transcript | None) -> list[tuple[float, float]] | None:
        return None if transcript is None else [(w.start, w.end) for w in transcript.words]

    return [
        transcript.key
        for transcript in theirs.transcripts
        if transcript.track_id in lanes
        and times(transcript) != times(before.transcript_by_key(transcript.key))
    ]


def _move_new_ranges(
    merged: EpisodeProject,
    before: EpisodeProject,
    theirs: EpisodeProject,
    moves: Sequence[CutOut | Opened],
) -> None:
    """Point suggestions on an exact range at their own audio, where the cuts left it whole.

    One that a cut changed stays, and its approval asks to select the range again.
    """
    had = {edit.id: edit.exact_range for edit in before.edit_decisions}
    new = {
        edit.id
        for edit in theirs.edit_decisions
        if edit.exact_range is not None
        and not edit.applied
        and edit.exact_range != had.get(edit.id)
    }
    if not new:
        return
    speakers = dialogue_track_ids(before)
    after = follow_moves(
        merged,
        [edit for edit in merged.edit_decisions if edit.id in new],
        [(moved_tracks(theirs, move, speakers), move) for move in moves],
    )
    moved = {edit.id: edit for edit in after}
    merged.edit_decisions = [moved.get(edit.id, edit) for edit in merged.edit_decisions]
    seal_waiting_ranges(merged, waiting_range_media(theirs))
