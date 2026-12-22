"""Prepare a de-bleed run's audio with no project lock held."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal, get_args

from podcast_mcp.engines.debleed_plan import prepare_project_debleed
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.project_state import snapshot_project
from podcast_mcp.util.tracks import existing_stem_path

DebleedCommand = Literal["DebleedTracks", "SetTrackDebleed"]
PREPARED_COMMANDS = frozenset(get_args(DebleedCommand))


def prepare_debleed(
    ws: ProjectWorkspace,
    command_type: DebleedCommand,
    payload: Mapping[str, Any],
    *,
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> str | None:
    """Fill the de-bleed cache; why ``DebleedTracks`` would change nothing, else ``None``."""
    with ws.transaction():
        snap = snapshot_project(ws.project)
    force = bool(payload.get("force", False))
    if command_type == "SetTrackDebleed":
        track = snap.track_by_id(str(payload["track_id"]))
        if track is None or not payload["enabled"] or existing_stem_path(snap, track.id) is None:
            return None
        track.debleed_disabled = False
    idle = prepare_project_debleed(
        snap, ws.effective_config(), force=force, progress=progress, cancel_check=cancel_check
    )
    if idle is None or command_type == "SetTrackDebleed":
        return None
    return ", ".join(sorted({o.reason for o in idle if o.reason})) or "no dialogue tracks"
