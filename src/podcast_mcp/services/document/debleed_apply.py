"""The metadata-only half of de-bleed: runs inside ``ws.mutate`` on a prepared plan."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits.pipeline_restorers import apply_and_archive_debleed
from podcast_mcp.engines.debleed_plan import apply_prepared_debleed
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.services.document.analysis_edit_results import (
    DebleedTrackOutcomeWire,
    DebleedTracksResult,
    SetTrackDebleedResult,
)
from podcast_mcp.services.pipeline import rerender_preview
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.tracks import existing_stem_path


def apply_debleed_to_project(
    p: EpisodeProject,
    defaults: dict[str, Any],
    *,
    force: bool,
    progress: ProgressReporter | None = None,
) -> DebleedTracksResult:
    dialogue = [t for t in p.tracks if t.role == TrackRole.DIALOGUE]
    prev_map = {
        t.id: t.debleed.model_copy(deep=True) if t.debleed is not None else None for t in dialogue
    }
    outcomes = apply_prepared_debleed(p, defaults, force=force)
    updates = [
        (track, prev_map.get(track.id), track.debleed)
        for track in dialogue
        if prev_map.get(track.id) != track.debleed
    ]
    if updates:
        apply_and_archive_debleed(p, updates)
        if any(existing_stem_path(p, t.id) is not None for t in dialogue):
            rerender_preview(p, reconcile=False, progress=progress, defaults=defaults)
    rows: list[DebleedTrackOutcomeWire] = [
        {
            "track_id": o.track_id,
            "status": o.status,
            "reason": o.reason,
            "reduction_db": o.debleed.reduction_db if o.debleed is not None else 0.0,
            "bleed_before_db": None,
            "bleed_after_db": None,
            "span_count": len(o.debleed.spans) if o.debleed is not None else 0,
        }
        for o in outcomes
    ]
    return {
        "applied_count": sum(1 for o in outcomes if o.status == "applied"),
        "cached_count": sum(1 for o in outcomes if o.status == "cached"),
        "unchanged_count": sum(1 for o in outcomes if o.status == "unchanged"),
        "skipped_count": sum(1 for o in outcomes if o.status == "skipped"),
        "tracks": rows,
    }


def apply_track_debleed_to_project(
    p: EpisodeProject, tid: str, enabled: bool, defaults: dict[str, Any]
) -> SetTrackDebleedResult:
    track = p.track_by_id(tid)
    if track is None:
        raise CodedValueError(f"Track {tid!r} not found", code="track_not_found")
    prev = track.debleed.model_copy(deep=True) if track.debleed is not None else None
    track.debleed_disabled = not enabled
    has_stem = existing_stem_path(p, tid) is not None
    if not enabled:
        track.debleed = None
        if prev is not None:
            apply_and_archive_debleed(p, [(track, prev, None)])
    elif has_stem:
        apply_prepared_debleed(p, defaults)
        if prev != track.debleed:
            apply_and_archive_debleed(p, [(track, prev, track.debleed)])
    if has_stem:
        rerender_preview(p, reconcile=False, defaults=defaults)
    return {"track_id": tid, "enabled": enabled, "debleed_disabled": track.debleed_disabled}
