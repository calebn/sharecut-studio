"""Advisory preparation of the exact raw-recording level profile."""

from __future__ import annotations

import logging
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import BaseModel

from podcast_mcp.services.app import ProjectWorkspace, is_workspace_warmup_suspended
from podcast_mcp.util.process import low_priority
from podcast_mcp.util.workspace_admission import WorkspaceBusyError, operation

log = logging.getLogger(__name__)

ProfileRate = Literal[8000, 16000]


class ProfileWarmResult(BaseModel):
    status: Literal["ready", "unavailable", "deferred"]


# This slot belongs only to speculative profile work. Foreground edits never acquire it.
_profile_slot = Lock()


def warm_level_profile(
    project_path: Path, track_id: str, sample_rate: ProfileRate
) -> ProfileWarmResult:
    from podcast_mcp.edits.audio_cache import track_level_profile
    from podcast_mcp.models import TrackRole

    if not _profile_slot.acquire(blocking=False):
        return ProfileWarmResult(status="deferred")
    try:
        workspace = project_path.parent
        if is_workspace_warmup_suspended(workspace):
            return ProfileWarmResult(status="deferred")
        with operation(workspace, timeout=0.05):
            if is_workspace_warmup_suspended(workspace):
                return ProfileWarmResult(status="deferred")
            project = ProjectWorkspace.open(project_path, adopt=False).project
            track = project.track_by_id(track_id)
            if track is None or track.role != TrackRole.DIALOGUE or track.media is None:
                return ProfileWarmResult(status="unavailable")
            try:
                with low_priority():
                    track_level_profile(project, track_id, sample_rate=sample_rate, record=True)
            except Exception:
                log.debug("could not prepare level profile for %s", track_id, exc_info=True)
                return ProfileWarmResult(status="unavailable")
            return ProfileWarmResult(status="ready")
    except WorkspaceBusyError:
        return ProfileWarmResult(status="deferred")
    finally:
        _profile_slot.release()
