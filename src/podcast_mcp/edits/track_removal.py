"""What a removed track leaves behind: its suggestions, and its part of the cuts before it left."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from podcast_mcp.edits.insert_anchor import let_go_of_track
from podcast_mcp.edits.social_clip_lanes import settle_social_clips
from podcast_mcp.edits.tighten_hits import is_tighten_reason
from podcast_mcp.engines.alignment_key import forget_ingest_alignment
from podcast_mcp.engines.split_lanes import leave_split, left_name
from podcast_mcp.models import (
    AppliedEditRecord,
    EditDecision,
    EpisodeProject,
    ReinsertClips,
)

_PARTS = {"unmute": "spans", "rejoin_split": "pairs"}
"""The field that holds an inverse's per-track parts, where it isn't ``tracks``."""

_TRACK_KEYS = frozenset({"track_id", "track_ids", "dialogue_track_ids", "from_lane", "to_lane"})
CLIP_KEYS = frozenset({"clip_id", "clip_ids", "left_clip_id", "right_clip_id"})
_KEPT_COMMANDS = frozenset({"RemoveTrack", "MergeSpeakerLane", "AddTrack", "ImportMediaBatch"})
"""Commands whose ``track_id`` may be the track to add, and the removal or merge that settles its own item."""


def forget_track(
    project: EpisodeProject, track_id: str, *, kept: Collection[str] = frozenset()
) -> None:
    """Take ``track_id`` out of the waiting suggestions, applied edits, social clips, name titles and
    its split.

    Call it while the track's clips are still in ``project``. The applied edits in ``kept`` keep
    their part of it, which Restore refuses.
    """
    forget_ingest_alignment(project, track_id)
    leave_split(project, track_id)
    let_go_of_track(project, track_id, removed=True)
    settle_social_clips(project, track_id)
    clip_ids = {clip.id for clip in project.clips if clip.track_id == track_id}
    project.edit_decisions = [
        left
        for edit in project.edit_decisions
        if (left := edit if edit.applied else _without_track(edit, track_id, clip_ids)) is not None
    ]
    log = project.editorial.edit_log
    # A later cut may have taken the room tone of an earlier one.
    clip_ids.update(
        piece.id
        for record in log
        if isinstance(record.inverse, ReinsertClips)
        for seam in record.inverse.tracks
        if seam.track_id == track_id
        for piece in seam.removed
    )
    project.editorial.edit_log = [
        _refused(record, track_id)
        if record.id in kept
        else _restorable_without(record, track_id, clip_ids)
        for record in log
    ]
    track = project.track_by_id(track_id)
    shown = (track.speaker or track.label or "").strip() if track is not None else ""
    cut_away = [
        anchor.overlay
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
        for anchor in record.inverse.anchors
        if anchor.overlay is not None
    ]
    for overlay in [*project.timeline.program.overlays, *cut_away]:
        if overlay.kind == "lower_third" and overlay.ref == track_id and not overlay.name:
            overlay.name = shown or overlay.name  # a name title goes on saying who it was


def forget_speech_suggestions(project: EpisodeProject, track_id: str) -> None:
    """Drop the waiting cuts that Tighten found in the speech of a track that is no voice now."""
    project.edit_decisions = [
        edit
        for edit in project.edit_decisions
        if edit.applied or edit.track_id != track_id or not is_tighten_reason(edit.reason)
    ]


def drop_track(
    project: EpisodeProject, track_id: str, *, kept: Collection[str] = frozenset()
) -> None:
    """Take ``track_id`` out of the project with everything that is on it or about it.

    ``kept`` is as for :func:`forget_track`.
    """
    forget_track(project, track_id, kept=kept)
    project.tracks = [t for t in project.tracks if t.id != track_id]
    project.clips = [c for c in project.clips if c.track_id != track_id]
    project.transcripts = [t for t in project.transcripts if t.track_id != track_id]
    project.processing_chains = [c for c in project.processing_chains if c.track_id != track_id]
    project.automation_envelopes = [
        e for e in project.automation_envelopes if e.track_id != track_id
    ]


def _names_any(payload: Mapping[str, Any], track_id: str, clip_ids: Collection[str]) -> bool:
    """Whether a command's ``payload`` acts on the track or on one of its clips."""
    for key, value in payload.items():
        rows = value if isinstance(value, list) else [value]
        if key in _TRACK_KEYS and track_id in rows:
            return True
        if key in CLIP_KEYS and any(isinstance(v, str) and v in clip_ids for v in rows):
            return True
        if any(isinstance(v, dict) and _names_any(v, track_id, clip_ids) for v in rows):
            return True
    return False


def _without_track(
    edit: EditDecision, track_id: str, clip_ids: Collection[str]
) -> EditDecision | None:
    command = edit.command_proposal
    if command is not None:
        if command.command_type in _KEPT_COMMANDS:
            return edit
        # One that names the track can't run without it.
        acts = _names_any(command.payload, track_id, clip_ids) or track_id in (edit.track_ids or [])
        return None if acts else edit
    target = edit.exact_range
    if target is not None:
        named = target.track_ids
    else:
        named = edit.track_ids or ([edit.track_id] if edit.track_id else [])
    left = [t for t in named if t != track_id]
    if named and not left:
        return None
    update: dict[str, object] = {}
    if target is not None and len(left) < len(named):
        update["exact_range"] = target.model_copy(
            update={
                "track_ids": left,
                "clips": [c for c in target.clips if c.track_id != track_id],
                "media_seals": {t: s for t, s in target.media_seals.items() if t != track_id},
            }
        )
    if edit.track_ids and track_id in edit.track_ids:
        update["track_ids"] = left
    if edit.track_id == track_id:
        update["track_id"] = left[0]
    if edit.cut_speech is not None:
        peers = [t for t in edit.cut_speech.tracks if t.track_id != track_id]
        if len(peers) < len(edit.cut_speech.tracks):
            update["cut_speech"] = (
                edit.cut_speech.model_copy(update={"tracks": peers}) if peers else None
            )
    ducking = edit.ducking_proposal
    if ducking is not None:
        speakers = [t for t in ducking.dialogue_track_ids or [] if t != track_id]
        if ducking.dialogue_track_ids and not speakers:
            return None
        update["ducking_proposal"] = ducking.model_copy(
            update={
                "track_ids": [t for t in ducking.track_ids or [] if t != track_id] or None,
                "dialogue_track_ids": speakers or None,
                "target_track_ids": [t for t in ducking.target_track_ids if t != track_id],
            }
        )
    return edit.model_copy(update=update) if update else edit


def _refused(record: AppliedEditRecord, track_id: str) -> AppliedEditRecord:
    """``record`` with its part of the track under a name that no new track can have."""
    inverse = record.inverse
    if inverse is None:
        return record
    field = _PARTS.get(inverse.kind, "tracks")
    parts = [
        part.model_copy(update={"track_id": left_name(track_id)})
        if part.track_id == track_id
        else part
        for part in getattr(inverse, field)
    ]
    return record.model_copy(update={"inverse": inverse.model_copy(update={field: parts})})


def _restorable_without(
    record: AppliedEditRecord, track_id: str, clip_ids: Collection[str]
) -> AppliedEditRecord:
    """``record`` for the other tracks, so putting those back is its whole restore.

    One that has nothing to put back on another track keeps its part, and Restore refuses it.
    """
    inverse = record.inverse
    if inverse is None:
        return record
    field = _PARTS.get(inverse.kind, "tracks")
    parts = getattr(inverse, field)
    left = [part for part in parts if part.track_id != track_id]
    if len(left) == len(parts):
        return record
    if not left:
        return _refused(record, track_id)
    update: dict[str, object] = {field: left}
    if isinstance(inverse, ReinsertClips):
        if not any(part.removed for part in left):
            return _refused(record, track_id)
        if inverse.pad is not None:
            kept = [clip_id for clip_id in inverse.pad.clip_ids if clip_id not in clip_ids]
            update["pad"] = inverse.pad.model_copy(update={"clip_ids": kept})
    return record.model_copy(
        update={
            "track_ids": [t for t in record.track_ids if t != track_id],
            "inverse": inverse.model_copy(update=update),
        }
    )
