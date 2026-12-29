"""Provably-exact individual undo restorers and archive writers for pipeline auto-edits (#3114)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.edit_log_archive import archive_timeline_op
from podcast_mcp.edits.extracted_bed import clear_extracted_bed
from podcast_mcp.models import (
    AppliedEditRecord,
    BalanceBasis,
    ClearExtractedBed,
    DebleedBefore,
    EpisodeProject,
    ExtractedBedEntry,
    GateFill,
    GateFillBefore,
    RestoreDebleed,
    RestoreGateFill,
    RestoreTrackLevels,
    Track,
    TrackDebleed,
    TrackLevelBefore,
)
from podcast_mcp.util.tracks import cleaned_file_missing


@dataclass(frozen=True)
class TrackStateConflict:
    """Typed conflict returned when a pipeline auto-edit inverse can no longer apply cleanly."""

    code: str
    message: str
    track_id: str | None = None
    blocked_by: tuple[str, ...] = ()


def plan_restore_track_levels(
    project: EpisodeProject, inverse: RestoreTrackLevels
) -> TrackStateConflict | None:
    """Verify every track's staging gain and balance basis still match the recorded apply state."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            return TrackStateConflict(
                code="track_missing",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} is no longer in the project.",
            )
        if not (
            math.isclose(track.gain_db, entry.applied_gain_db, abs_tol=1e-6)
            and track.balance_basis == entry.applied_balance_basis
        ):
            return TrackStateConflict(
                code="track_levels_changed",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} levels changed after this auto-balance.",
            )
    return None


def apply_restore_track_levels(project: EpisodeProject, inverse: RestoreTrackLevels) -> None:
    """Restore each track's staging ``gain_db`` and ``balance_basis``."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            continue
        track.gain_db = entry.prev_gain_db
        track.balance_basis = (
            entry.prev_balance_basis.model_copy(deep=True)
            if entry.prev_balance_basis is not None
            else None
        )


def plan_clear_extracted_bed(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ClearExtractedBed,
    batch: frozenset[str],
) -> TrackStateConflict | None:
    """Verify every track still holds the exact extracted room-tone bed this record created."""
    log = project.editorial.edit_log
    idx = next((i for i, r in enumerate(log) if r.id == record.id), -1)
    later = log[idx + 1 :] if idx >= 0 else []
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            return TrackStateConflict(
                code="track_missing",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} is no longer in the project.",
            )
        later_ids = tuple(
            r.id
            for r in later
            if r.id not in batch
            and isinstance(r.inverse, ClearExtractedBed)
            and any(e.track_id == entry.track_id for e in r.inverse.tracks)
        )
        if later_ids:
            return TrackStateConflict(
                code="room_tone_changed",
                track_id=entry.track_id,
                blocked_by=later_ids,
                message=(
                    f"A later room-tone extraction covers track {entry.track_id}. "
                    f"Restore {', '.join(later_ids)} first."
                ),
            )
        if (
            track.room_tone is None
            or track.room_tone_origin is None
            or track.room_tone.path != entry.path
            or track.room_tone_origin.file_sha256 != entry.file_sha256
        ):
            return TrackStateConflict(
                code="room_tone_changed",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} room-tone bed changed after extraction.",
            )
    return None


def apply_clear_extracted_bed(project: EpisodeProject, inverse: ClearExtractedBed) -> None:
    """Clear the extracted bed from every track recorded in *inverse*."""
    for entry in inverse.tracks:
        clear_extracted_bed(project, entry.track_id)


def _earlier_file_missing(
    project: EpisodeProject, track: Track, earlier: GateFill | TrackDebleed | None
) -> TrackStateConflict | None:
    """A conflict when the file to go back to is gone, as in a copy: the raw recording would play."""
    if earlier is None or not cleaned_file_missing(project, earlier.path):
        return None
    return TrackStateConflict(
        code="cleaned_file_missing",
        track_id=track.id,
        message=f"The audio file that {track.label} would go back to is gone.",
    )


def plan_restore_gate_fill(
    project: EpisodeProject, inverse: RestoreGateFill
) -> TrackStateConflict | None:
    """Verify every track's ``gate_fill`` still matches what the step wrote."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            return TrackStateConflict(
                code="track_missing",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} is no longer in the project.",
            )
        if track.gate_fill != entry.applied_gate_fill:
            return TrackStateConflict(
                code="gate_fill_changed",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} gate fill changed after this step.",
            )
        if missing := _earlier_file_missing(project, track, entry.prev_gate_fill):
            return missing
    return None


def apply_restore_gate_fill(project: EpisodeProject, inverse: RestoreGateFill) -> None:
    """Restore each track's ``gate_fill`` to its prior value."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            continue
        track.gate_fill = (
            entry.prev_gate_fill.model_copy(deep=True) if entry.prev_gate_fill is not None else None
        )


def apply_and_archive_balance(
    project: EpisodeProject,
    staged: Sequence[tuple[Track, float, float, bool, str]],
    *,
    target_lufs: float,
    silent: Sequence[Track] = (),
) -> AppliedEditRecord | None:
    """Apply staged balance changes and append a ``RestoreTrackLevels`` record when any track moved.

    The ``silent`` tracks go back to 0 dB.
    """
    entries: list[TrackLevelBefore] = []
    levels: list[tuple[Track, float, BalanceBasis | None]] = [
        (track, gain, BalanceBasis(digest=digest, measured_lufs=lufs, speech_gated=gated))
        for track, gain, lufs, gated, digest in staged
    ]
    for track, gain, new_basis in [*levels, *((track, 0.0, None) for track in silent)]:
        prev_gain = track.gain_db
        prev_basis = (
            track.balance_basis.model_copy(deep=True) if track.balance_basis is not None else None
        )
        track.gain_db = gain
        track.balance_basis = new_basis
        if math.isclose(prev_gain, gain, abs_tol=1e-9) and prev_basis == new_basis:
            continue
        entries.append(
            TrackLevelBefore(
                track_id=track.id,
                prev_gain_db=prev_gain,
                applied_gain_db=gain,
                prev_balance_basis=prev_basis,
                applied_balance_basis=new_basis and new_basis.model_copy(deep=True),
            )
        )
    if not entries:
        return None
    return archive_timeline_op(
        project,
        operation="balance_levels",
        track_ids=[e.track_id for e in entries],
        reason=f"target {target_lufs:g} LUFS",
        params={"target_lufs": target_lufs},
        inverse=RestoreTrackLevels(tracks=entries),
    )


def archive_extracted_beds(
    project: EpisodeProject, extracted: Sequence[tuple[str, bool]]
) -> AppliedEditRecord | None:
    """Record ``ClearExtractedBed`` for fresh beds; replaced beds stay history-only."""
    exact_entries: list[ExtractedBedEntry] = []
    replaced_ids: list[str] = []
    for tid, had_prior_bed in extracted:
        track = project.track_by_id(tid)
        if track is None or track.room_tone is None or track.room_tone_origin is None:
            continue
        if had_prior_bed:
            replaced_ids.append(tid)
            continue
        exact_entries.append(
            ExtractedBedEntry(
                track_id=tid,
                path=track.room_tone.path,
                file_sha256=track.room_tone_origin.file_sha256,
            )
        )
    record: AppliedEditRecord | None = None
    if exact_entries:
        record = archive_timeline_op(
            project,
            operation="extract_room_tone_beds",
            track_ids=[e.track_id for e in exact_entries],
            reason="extracted room tone",
            inverse=ClearExtractedBed(tracks=exact_entries),
        )
    if replaced_ids:
        replaced_record = archive_timeline_op(
            project,
            operation="extract_room_tone_beds",
            track_ids=replaced_ids,
            reason="replaced extracted room tone",
            inverse=None,
        )
        record = record or replaced_record
    return record


def apply_and_archive_gate_fill(
    project: EpisodeProject,
    updates: Sequence[tuple[Track, GateFill | None]],
    *,
    mode: str,
) -> AppliedEditRecord | None:
    """Apply ``gate_fill`` updates and record a ``RestoreGateFill`` inverse for changed tracks."""
    entries: list[GateFillBefore] = []
    for track, next_fill in updates:
        prev_fill = track.gate_fill.model_copy(deep=True) if track.gate_fill is not None else None
        track.gate_fill = next_fill
        if prev_fill == next_fill:
            continue
        entries.append(
            GateFillBefore(
                track_id=track.id,
                prev_gate_fill=prev_fill,
                applied_gate_fill=next_fill.model_copy(deep=True)
                if next_fill is not None
                else None,
            )
        )
    if not entries:
        return None
    return archive_timeline_op(
        project,
        operation="fill_gate_holes",
        track_ids=[e.track_id for e in entries],
        reason=f"mode {mode}",
        params={"mode": mode},
        inverse=RestoreGateFill(tracks=entries),
    )


def plan_restore_debleed(
    project: EpisodeProject, inverse: RestoreDebleed
) -> TrackStateConflict | None:
    """Verify every track's ``debleed`` metadata still matches the recorded apply state."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            return TrackStateConflict(
                code="track_missing",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} is no longer in the project.",
            )
        if track.debleed != entry.applied_debleed:
            return TrackStateConflict(
                code="debleed_changed",
                track_id=entry.track_id,
                message=f"Track {entry.track_id} de-bleed state changed after this run.",
            )
        if missing := _earlier_file_missing(project, track, entry.prev_debleed):
            return missing
    return None


def apply_restore_debleed(project: EpisodeProject, inverse: RestoreDebleed) -> None:
    """Restore each track's prior ``debleed`` metadata."""
    for entry in inverse.tracks:
        track = project.track_by_id(entry.track_id)
        if track is None:
            continue
        track.debleed = (
            entry.prev_debleed.model_copy(deep=True) if entry.prev_debleed is not None else None
        )


def apply_and_archive_debleed(
    project: EpisodeProject,
    updates: Sequence[tuple[Track, TrackDebleed | None, TrackDebleed | None]],
) -> AppliedEditRecord | None:
    """Record a ``RestoreDebleed`` inverse for tracks whose ``debleed`` state changed."""
    entries: list[DebleedBefore] = []
    for track, prev_debleed, next_debleed in updates:
        if prev_debleed == next_debleed:
            continue
        entries.append(
            DebleedBefore(
                track_id=track.id,
                prev_debleed=prev_debleed.model_copy(deep=True)
                if prev_debleed is not None
                else None,
                applied_debleed=next_debleed.model_copy(deep=True)
                if next_debleed is not None
                else None,
            )
        )
    if not entries:
        return None
    return archive_timeline_op(
        project,
        operation="debleed_tracks",
        track_ids=[e.track_id for e in entries],
        reason="pre-compression acoustic de-bleed",
        inverse=RestoreDebleed(tracks=entries),
    )
