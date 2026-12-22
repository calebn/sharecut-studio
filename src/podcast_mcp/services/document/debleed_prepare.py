"""Prepare a de-bleed run's audio with no project lock held."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal

from podcast_mcp.engines.debleed_plan import authored_digest, prepare_project_debleed
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.project_state import snapshot_project
from podcast_mcp.util.tracks import existing_stem_path

DebleedCommand = Literal["DebleedTracks", "SetTrackDebleed"]


def _run_copy(
    ws: ProjectWorkspace, command_type: DebleedCommand, payload: Mapping[str, Any]
) -> EpisodeProject | None:
    """A copy of the project as the command would run on it, or ``None`` when it runs no DSP."""
    with ws.transaction():
        snap = snapshot_project(ws.project)
    if command_type == "SetTrackDebleed":
        track = snap.track_by_id(str(payload["track_id"]))
        if track is None or not payload["enabled"] or existing_stem_path(snap, track.id) is None:
            return None
        track.debleed_disabled = False
    return snap


def debleed_switch(project: EpisodeProject, payload: Mapping[str, Any]) -> bool | None:
    """The named track's bypass flag, which a person can change while a run is prepared."""
    track = project.track_by_id(str(payload.get("track_id")))
    return None if track is None else track.debleed_disabled


def authored_inputs(
    ws: ProjectWorkspace, command_type: DebleedCommand, payload: Mapping[str, Any]
) -> str | None:
    """Digest of what a person set that the run reads; reconcile alone leaves it unchanged."""
    snap = _run_copy(ws, command_type, payload)
    return None if snap is None else authored_digest(snap, ws.effective_config())


def prepare_debleed(
    ws: ProjectWorkspace,
    command_type: DebleedCommand,
    payload: Mapping[str, Any],
    *,
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> str | None:
    """Fill the de-bleed cache; why ``DebleedTracks`` would change nothing, else ``None``."""
    snap = _run_copy(ws, command_type, payload)
    if snap is None:
        return None
    force = bool(payload.get("force", False))
    idle = prepare_project_debleed(
        snap, ws.effective_config(), force=force, progress=progress, cancel_check=cancel_check
    )
    if idle is None or command_type == "SetTrackDebleed":
        return None
    return ", ".join(sorted({o.reason for o in idle if o.reason})) or "no dialogue tracks"
