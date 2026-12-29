"""Document-dispatcher atomic commit for ``ImportMediaBatch``."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone_pool import schedule_room_tone_pool
from podcast_mcp.engines.track_media import (
    apply_full_span_media_asset,
    refresh_timeline_duration,
)
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    plan_media_import_batch,
    refuse_reserved_name,
    rollback_uncommitted_raw_files,
)
from podcast_mcp.services.media import (
    cleanup_staged_batch_best_effort,
    compare_new_audio,
    new_audio_distance,
    publish_staged_items,
    reserved_raw_paths,
    schedule_track_waveforms,
    validate_batch_id,
)
from podcast_mcp.util.project_state import project_file_revision
from podcast_mcp.util.tracks import unknown_track


class ImportMediaBatchTrackResult(TypedDict):
    track_id: str
    label: str
    rel_path: str
    duration_sec: float | None
    replaced: bool
    #: The names of cameras that were in sync with the old recording and have to be synced again.
    cameras_to_sync: list[str]


class ImportMediaBatchResult(TypedDict):
    batch_id: str
    tracks: list[ImportMediaBatchTrackResult]
    focus_track_id: str
    replaced_track_id: str | None


def compare_batch(ws: ProjectWorkspace, payload: Mapping[str, Any]) -> None:
    """Compare the files of ``ImportMediaBatch`` with the audio they replace, for the cameras that
    follow it. What the batch refuses is refused there."""
    with suppress(ValueError, OSError):
        batch_id = validate_batch_id(str(payload["batch_id"]))
        for plan in plan_media_import_batch(ws.project, batch_id, list(payload["items"])):
            if plan.replace_existing:
                compare_new_audio(ws.project, plan.track_id, plan.staged.audio_path)


def commit_media_import_batch(
    ws: ProjectWorkspace,
    *,
    batch_id: str,
    items: list[Mapping[str, Any]],
) -> ImportMediaBatchResult:
    """Atomically publish a validated staged batch into ``raw/`` and commit ONE history step."""
    valid_batch = validate_batch_id(batch_id)
    plans = plan_media_import_batch(ws.project, valid_batch, items)
    workspace_dir = ws.project.workspace_path()
    published = publish_staged_items(
        workspace_dir, [plan.staged for plan in plans], reserved_raw_paths(ws.project)
    )
    affected_ids = [plan.track_id for plan in plans]
    rev_before = project_file_revision(ws.project)
    out_of_sync: dict[str, list[str]] = {}

    def mutate(p: EpisodeProject) -> None:
        for pub in published:
            refuse_reserved_name(p, pub.rel_path)
        for plan, pub in zip(plans, published, strict=True):
            if plan.replace_existing:
                track = p.track_by_id(plan.track_id)
                if track is None:
                    raise unknown_track(plan.track_id)
                later = new_audio_distance(p, track.id, pub.raw_path)
                out_of_sync[track.id] = replace_track_audio(
                    p, track, pub.media_asset, later_sec=later
                )
            else:
                track = Track(
                    id=plan.track_id,
                    label=plan.label,
                    role=plan.role,
                    speaker=plan.speaker,
                )
                p.tracks.append(track)
                apply_full_span_media_asset(p, track, pub.media_asset)
        record_invalidation(p, track_ids=affected_ids, reason="other")
        refresh_timeline_duration(p)

    try:
        ws.mutate(
            f"before import media batch {valid_batch}",
            f"after import media batch {valid_batch}",
            mutate,
            operation="import_media_batch",
            params={
                "batch_id": valid_batch,
                "track_ids": affected_ids,
                "files": [pub.rel_path for pub in published],
            },
        )
    except BaseException:
        rollback_uncommitted_raw_files(ws.project, rev_before, [pub.raw_path for pub in published])
        raise

    cleanup_staged_batch_best_effort(workspace_dir, valid_batch)
    defaults = ws.effective_config()
    for plan in plans:
        track = ws.project.track_by_id(plan.track_id)
        if track is not None:
            schedule_track_waveforms(ws.project, track, defaults=defaults)
            if track.role == TrackRole.DIALOGUE:
                schedule_room_tone_pool(ws.project, plan.track_id)

    replaced_id = next((plan.track_id for plan in plans if plan.replace_existing), None)
    focus_id = plans[-1].track_id
    tracks_out: list[ImportMediaBatchTrackResult] = []
    for plan, pub in zip(plans, published, strict=True):
        track = ws.project.track_by_id(plan.track_id)
        tracks_out.append(
            {
                "track_id": plan.track_id,
                "label": (track.label if track is not None else None) or plan.label,
                "rel_path": pub.rel_path,
                "duration_sec": pub.media_asset.duration_sec,
                "replaced": plan.replace_existing,
                "cameras_to_sync": out_of_sync.get(plan.track_id, []),
            }
        )
    return {
        "batch_id": valid_batch,
        "tracks": tracks_out,
        "focus_track_id": focus_id,
        "replaced_track_id": replaced_id,
    }
