from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.heard_audio import heard_spans, heard_within
from podcast_mcp.engines.play_audit import mix_gains, premix_is_stale, premix_path, stem_is_fresh
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import (
    cached_timeline_snapshot,
    is_pinned_frozen,
)
from podcast_mcp.services.collaboration.review_versions import (
    REVIEW_ARTIFACTS_RELDIR,
    get_version,
)
from podcast_mcp.services.collaboration.share_pause import paused_snapshot_for
from podcast_mcp.services.media import review_guest_audio_path
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.workspace_admission import operation, project_ref


def premix_matches_timeline(project: EpisodeProject, defaults: EffectiveConfig) -> bool:
    return not premix_is_stale(project, defaults) and all(
        stem_is_fresh(project, tid, defaults=defaults) for tid in mix_gains(project)
    )


def require_current_range_mix(project: EpisodeProject, defaults: EffectiveConfig) -> None:
    if premix_path(project).is_file() and not premix_matches_timeline(project, defaults):
        raise CodedValueError(
            "Mix out of date. Ask the host to Refresh before playing this range.",
            code="mix_out_of_date",
        )


def live_share_audio_path(ws: ProjectWorkspace, kind: str, track_id: str | None) -> Path:
    from podcast_mcp.gui.audio import resolve_viewer_audio

    stem = kind in ("stem", "processed")
    if stem and track_id and track_id not in {t.id for t in ws.project.tracks}:
        raise CodedKeyError("track not found", code="track_not_found")
    path = resolve_viewer_audio(ws, kind=kind, track_id=track_id, rerender=False)
    defaults = ws.effective_config()
    if stem:
        track = ws.project.track_by_id(str(track_id))
        if track is not None and track.muted:
            raise CodedValueError("This track is muted.", code="shared_track_muted")
        current = stem_is_fresh(ws.project, str(track_id), defaults=defaults)
    else:
        current = premix_matches_timeline(ws.project, defaults)
    if not current:
        raise CodedValueError(
            "This audio is older than the current edit.", code="shared_audio_out_of_date"
        )
    return path


def review_mix_is_shareable(row: Mapping[str, Any], ws: Any, version_id: str) -> bool:
    if is_pinned_frozen(row):
        return True
    get_version(ws.project, version_id)
    with operation(project_ref(ws.project)) as workspace:
        published = cached_timeline_snapshot(
            workspace, workspace.path / REVIEW_ARTIFACTS_RELDIR / version_id
        )
    if published is None or "heard" not in published:
        return False
    paused = paused_snapshot_for(row, ws)
    shared = heard_spans(ws.project) if paused is None else paused.get("heard")
    return shared is not None and heard_within(published["heard"], shared)


def shared_review_audio_path(row: Mapping[str, Any], ws: Any, version_id: str) -> Path:
    path = review_guest_audio_path(ws.project, version_id)
    if not review_mix_is_shareable(row, ws, version_id):
        raise CodedValueError(
            "This mix includes audio that was since cut or muted.",
            code="review_mix_out_of_date",
        )
    return path
