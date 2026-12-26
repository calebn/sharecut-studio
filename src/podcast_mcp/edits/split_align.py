"""Aligns the lanes of a speaker split as the one recording they are.

Every lane plays the same file, so all of them are late by the same time. Placed one by one,
each would be judged by its own speaker's words alone, and a lane that moved without the
others would open a hole or an echo at each hand-over.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from podcast_mcp.edits.align_apply import (
    ClipGeometry,
    restore_clip_geometry,
    snapshot_clip_geometry,
)
from podcast_mcp.edits.align_artifact import without_accepted_takes
from podcast_mcp.edits.align_clips import (
    DURATION_EPS_SEC,
    _equal_duration_units,
    dialogue_align_units,
    ingest_alignment_meta_key,
)
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.engines.split_lanes import split_lane_ids
from podcast_mcp.engines.track_media import refresh_timeline_duration
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

APART = "the lanes of a speaker split would come apart; track left unchanged"


@dataclass(frozen=True)
class Follower:
    """A clip that goes where another lane's clip of the same audio goes."""

    lead_track: Track
    lead: Clip
    track: Track
    clip: Clip


@dataclass(frozen=True)
class LooseSplit:
    """The clips of a split that does not fold, with their places and records before Align."""

    clips: list[Clip]
    places: list[ClipGeometry]
    records: dict[str, SpeakerIngestAlignment | None]


@dataclass
class FoldedSplits:
    """``project`` as Align sees it: one lane, with everybody's words, per split recording.

    ``view`` shares its clips and tracks with ``project``, and is ``project`` itself when no
    lanes fold.
    """

    project: EpisodeProject
    view: EpisodeProject
    followers: list[Follower] = field(default_factory=list)
    loose: list[LooseSplit] = field(default_factory=list)


def _split_lanes(project: EpisodeProject) -> Iterator[list[Track]]:
    """The tracks of each split that still play one recording, where more than one is left."""
    for split in project.editorial.speaker_splits:
        ids = split_lane_ids(split)
        by_file: dict[str | None, list[Track]] = {}
        for track in project.tracks:
            if track.id in ids:
                by_file.setdefault(track.media.path if track.media else None, []).append(track)
        yield from (lanes for lanes in by_file.values() if len(lanes) > 1)


def _own_clips(project: EpisodeProject, track_id: str) -> list[Clip]:
    clips = [c for c in project.clips if c.track_id == track_id and c.source_id is None]
    return sorted(clips, key=lambda c: (c.timeline_start, c.source_start))


def _place(clip: Clip) -> tuple[object, ...]:
    return clip.source_start, clip.source_end, clip.timeline_start, clip.timing


def _followers(lanes: list[Track], clips: list[list[Clip]]) -> list[Follower] | None:
    """Every later lane's clips with the first lane's; None unless all lie in the same places."""
    if any(lane.role != TrackRole.DIALOGUE for lane in lanes):
        return None
    leads, *others = clips
    if any([_place(c) for c in own] != [_place(c) for c in leads] for own in others):
        return None
    return [
        Follower(lanes[0], lead, lane, clip)
        for lane, own in zip(lanes[1:], others, strict=True)
        for lead, clip in zip(leads, own, strict=True)
    ]


def fold_split_lanes(project: EpisodeProject) -> FoldedSplits:
    """See :class:`FoldedSplits`. A split folds only when all its lanes lie in the same places."""
    folded = FoldedSplits(project, project)
    for lanes in _split_lanes(project):
        clips = [_own_clips(project, lane.id) for lane in lanes]
        if (followers := _followers(lanes, clips)) is None:
            folded.loose.append(_loose(project, [clip for own in clips for clip in own]))
        else:
            folded.followers += followers
    if folded.followers:
        folded.view = _view(project, folded.followers)
    return folded


def equal_duration_dialogue(project: EpisodeProject) -> tuple[list[str], float] | None:
    """Track ids + duration when every dialogue file shares one length (likely pre-aligned).

    The lanes of a speaker split are one file.
    """
    view = without_accepted_takes(fold_split_lanes(project).view)
    return _equal_duration_units(view, dialogue_align_units(view))


def _loose(project: EpisodeProject, clips: list[Clip]) -> LooseSplit:
    held = project.meta.ingest_alignment or {}
    keys = [key for clip in clips if (key := _record_key(project, clip)) is not None]
    records = {key: held.get(key) for key in keys}
    return LooseSplit(clips, snapshot_clip_geometry(project, clips), records)


def _view(project: EpisodeProject, followers: list[Follower]) -> EpisodeProject:
    gone = {id(f.clip) for f in followers}
    clips = [c for c in project.clips if id(c) not in gone]
    leads = {f.track.id: f.lead_track.id for f in followers}
    kept = {c.track_id for c in clips}
    words: dict[str, list[TranscriptWord]] = {}
    transcripts: list[Transcript] = []
    for transcript in project.transcripts:
        lead = leads.get(transcript.track_id, transcript.track_id)
        if transcript.source_id is None and lead in leads.values():
            words.setdefault(lead, []).extend(transcript.words)
        else:
            transcripts.append(transcript)
    transcripts += [
        Transcript(track_id=lead, words=sorted(heard, key=lambda w: w.start))
        for lead, heard in words.items()
    ]
    tracks = [t for t in project.tracks if t.id not in leads or t.id in kept]
    timeline = project.timeline.model_copy(update={"clips": clips, "tracks": tracks})
    data = project.transcript_data.model_copy(update={"per_track": transcripts})
    view = project.model_copy(update={"timeline": timeline, "transcript_data": data})
    records = _renamed(project, project, view)
    for f in followers:
        held = records.get(_record_key(project, f.clip) or "")
        if held is not None and held.align_method == "manual":  # a pin on one lane pins them all
            records[_record_key(view, f.lead) or ""] = held
    view.meta = project.meta.model_copy(update={"ingest_alignment": records or None})
    return view


def _record_key(project: EpisodeProject, clip: Clip) -> str | None:
    """The name of ``clip``'s record in ``meta.ingest_alignment``, among ``project``'s tracks."""
    if (track := project.track_by_id(clip.track_id)) is None:
        return None
    several = sum(c.track_id == track.id for c in project.clips) > 1
    return ingest_alignment_meta_key(project, track, clip, multi_clip=several)


def _renamed(
    held: EpisodeProject, source: EpisodeProject, target: EpisodeProject
) -> dict[str, SpeakerIngestAlignment]:
    """``held``'s alignment records, under the names ``target`` has for them instead of ``source``'s.

    A record is named after the speaker only where that names one clip, and a view has fewer.
    """
    records = dict(held.meta.ingest_alignment or {})
    shared = {id(clip) for clip in target.clips}
    names = [
        (_record_key(source, clip), _record_key(target, clip))
        for clip in source.clips
        if id(clip) in shared
    ]
    moved = {
        new: records.pop(old)
        for old, new in names
        if old is not None and new is not None and old != new and old in records
    }
    return records | moved


def settle_split_lanes(folded: FoldedSplits, result: AlignResult) -> None:
    """Take what aligning the view did over to every lane, and move no lane without the others."""
    project, view = folded.project, folded.view
    if view is not project:
        known = {id(clip) for clip in project.clips}
        project.clips.extend(clip for clip in view.clips if id(clip) not in known)
        project.meta.ingest_alignment = _renamed(view, view, project) or None
        _follow_leads(project, folded.followers, result)
    for split in folded.loose:
        _hold_together(project, split, result)
    refresh_timeline_duration(project)


def _follow_leads(project: EpisodeProject, followers: list[Follower], result: AlignResult) -> None:
    plans = {(plan.track_id, plan.clip_id): plan for plan in result.plans}
    records = dict(project.meta.ingest_alignment or {})
    retained = set(result._retained_timed_clips)
    for f in followers:
        f.clip.source_start, f.clip.source_end = f.lead.source_start, f.lead.source_end
        f.clip.timeline_start = f.lead.timeline_start
        f.clip.timing = f.lead.timing.model_copy(deep=True) if f.lead.timing else None
        if (plan := plans.get((f.lead_track.id, f.lead.id))) is not None:
            result.plans.append(replace(plan, track_id=f.track.id, clip_id=f.clip.id))
        if (f.lead_track.id, f.lead.id) in retained:
            retained.add((f.track.id, f.clip.id))
        record = records.get(_record_key(project, f.lead) or "")
        if record is not None and (key := _record_key(project, f.clip)) is not None:
            records[key] = record.model_copy(deep=True)
    result._retained_timed_clips = frozenset(retained)
    project.meta.ingest_alignment = records or None


def _hold_together(project: EpisodeProject, split: LooseSplit, result: AlignResult) -> None:
    """Put a split's lanes back unless all of them moved by the same time."""
    moved = [
        (clip.timeline_start - clip.source_start) - (timeline_start - source_start)
        for clip, (_t, _c, source_start, _e, timeline_start, _timing) in zip(
            split.clips, split.places, strict=True
        )
    ]
    if not moved or max(moved) - min(moved) <= DURATION_EPS_SEC:
        return
    restore_clip_geometry(project, split.places)
    ours = {(clip.track_id, clip.id) for clip in split.clips}
    for plan in result.plans:
        if (plan.track_id, plan.clip_id) in ours and plan.skipped_reason is None:
            plan.skipped_reason = APART
    records = dict(project.meta.ingest_alignment or {})
    for key, record in split.records.items():
        records.pop(key, None)
        if record is not None:
            records[key] = record
    project.meta.ingest_alignment = records or None
