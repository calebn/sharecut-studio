from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.heard_audio import (
    heard_spans,
    heard_within,
    premix_matches_timeline,
    recording_spans,
)
from podcast_mcp.engines.play_audit import premix_path, stem_is_fresh
from podcast_mcp.export.held_audio import held_audio
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import (
    cached_timeline_snapshot,
)
from podcast_mcp.services.collaboration.review_versions import (
    REVIEW_ARTIFACTS_RELDIR,
    get_version,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    ReviewRole,
    review_role_for_capabilities,
)
from podcast_mcp.services.collaboration.share_pause import (
    paused_snapshot_for,
    snapshot_for_share,
)
from podcast_mcp.services.document import ListedFiles, ServedFile
from podcast_mcp.services.media import review_guest_audio_path
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.workspace_admission import operation, project_ref


def require_current_range_mix(project: EpisodeProject, defaults: EffectiveConfig) -> None:
    if premix_path(project).is_file() and not premix_matches_timeline(project, defaults):
        raise CodedValueError(
            "Mix out of date. Ask the host to Refresh before playing this range.",
            code="mix_out_of_date",
        )


def require_current_live_audio(ws: ProjectWorkspace, kind: str, track_id: str | None) -> None:
    defaults = ws.effective_config()
    if kind in ("stem", "processed"):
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


def keeps_pinned_mix(row: Mapping[str, Any]) -> bool:
    role = review_role_for_capabilities(list(row.get("capabilities") or []))
    return not row.get("follow_latest") and role != ReviewRole.EDITOR


def review_mix_is_shareable(row: Mapping[str, Any], ws: Any, version_id: str) -> bool:
    if keeps_pinned_mix(row):
        return True
    get_version(ws.project, version_id)
    with operation(project_ref(ws.project)) as workspace:
        published = cached_timeline_snapshot(
            workspace, workspace.path / REVIEW_ARTIFACTS_RELDIR / version_id
        )
    if published is None or "heard" not in published:
        return False
    shared = shared_heard(row, ws)
    return shared is not None and heard_within(published["heard"], shared)


def shared_heard(row: Mapping[str, Any], ws: Any) -> Mapping[str, Any] | None:
    paused = paused_snapshot_for(row, ws)
    return heard_spans(ws.project) if paused is None else paused.get("heard")


def shared_export_files(row: Mapping[str, Any], ws: Any, listed: ListedFiles) -> ListedFiles:
    shared = shared_heard(row, ws)

    def servable(found: ServedFile) -> bool:
        if found.kind != "audio":
            return True
        held = held_audio(ws.project, found.id, (found.size, found.mtime_ns))
        return held is not None and shared is not None and heard_within(held, shared)

    return [(entry, found) for entry, found in listed if servable(found)]


def shared_review_audio_path(row: Mapping[str, Any], ws: Any, version_id: str) -> Path:
    path = review_guest_audio_path(ws.project, version_id)
    if not review_mix_is_shareable(row, ws, version_id):
        raise CodedValueError(
            "This mix includes audio that was since cut or muted.",
            code="review_mix_out_of_date",
        )
    return path


_DRAWN: BoundedCache[tuple[object, ...], Mapping[str, tuple[tuple[float, float], ...]]] = (
    BoundedCache(32)
)


def drawn_spans(
    row: Mapping[str, Any], ws: Any
) -> Mapping[str, tuple[tuple[float, float], ...]] | None:
    snapshot = snapshot_for_share(row, ws)
    heard: Mapping[str, Any] | None
    if snapshot is None:
        heard = heard_spans(ws.project)
    else:
        heard = snapshot.get("drawn", snapshot.get("heard"))
    return None if heard is None else recording_spans(ws.project, heard)


def cached_drawn_spans(
    row: Mapping[str, Any], project_path: Path, open_workspace: Callable[[], Any]
) -> Mapping[str, tuple[tuple[float, float], ...]] | None:
    key = (
        str(project_path),
        file_revision(project_path),
        row.get("id"),
        row.get("review_version_id"),
        row.get("paused"),
        row.get("paused_at"),
    )
    found = _DRAWN.get(key)
    if found is None:
        found = drawn_spans(row, open_workspace())
        if found is not None:
            _DRAWN.put(key, found)
    return found
