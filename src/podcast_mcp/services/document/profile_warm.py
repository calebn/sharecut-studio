"""Advisory preparation of the exact raw-recording level profile."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from podcast_mcp.services.app import ProjectWorkspace, is_workspace_warmup_suspended
from podcast_mcp.util.process import low_priority
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import WorkspaceBusyError, operation

log = logging.getLogger(__name__)

ProfileRate = Literal[8000, 16000]


class ProfileWarmResult(BaseModel):
    status: Literal["ready", "unavailable", "deferred", "cancelled"]


class ProfileWarmCancelResult(BaseModel):
    status: Literal["requested", "inactive"]


@dataclass
class _Preparation:
    path: Path
    operation_id: UUID
    cancel: Event = field(default_factory=Event)


# Only a single speculative operation is admitted; foreground work never takes this slot.
_profile_lock = Lock()
_profile_active: _Preparation | None = None


def cancel_level_profile(project_path: Path, operation_id: UUID) -> ProfileWarmCancelResult:
    with _profile_lock:
        active = _profile_active
        if active is None or (active.path, active.operation_id) != (project_path, operation_id):
            return ProfileWarmCancelResult(status="inactive")
        active.cancel.set()
        return ProfileWarmCancelResult(status="requested")


def warm_level_profile(
    project_path: Path, track_id: str, sample_rate: ProfileRate, operation_id: UUID
) -> ProfileWarmResult:
    from podcast_mcp.edits.audio_cache import track_level_profile
    from podcast_mcp.models import TrackRole

    global _profile_active
    active = _Preparation(project_path, operation_id)
    with _profile_lock:
        if _profile_active is not None:
            return ProfileWarmResult(status="deferred")
        _profile_active = active
    try:
        workspace = project_path.parent
        if active.cancel.is_set():
            return ProfileWarmResult(status="cancelled")
        if is_workspace_warmup_suspended(workspace):
            return ProfileWarmResult(status="deferred")
        with operation(workspace, timeout=0.05):
            if active.cancel.is_set():
                return ProfileWarmResult(status="cancelled")
            if is_workspace_warmup_suspended(workspace):
                return ProfileWarmResult(status="deferred")
            project = ProjectWorkspace.open(project_path, adopt=False).project
            track = project.track_by_id(track_id)
            if track is None or track.role != TrackRole.DIALOGUE or track.media is None:
                return ProfileWarmResult(status="unavailable")
            try:
                with low_priority():
                    track_level_profile(
                        project,
                        track_id,
                        sample_rate=sample_rate,
                        record=True,
                        cancel_check=active.cancel.is_set,
                    )
            except CancelledProgress:
                return ProfileWarmResult(status="cancelled")
            except Exception:
                log.debug("could not prepare level profile for %s", track_id, exc_info=True)
                return ProfileWarmResult(status="unavailable")
            return ProfileWarmResult(status="ready")
    except WorkspaceBusyError:
        return ProfileWarmResult(status="cancelled" if active.cancel.is_set() else "deferred")
    finally:
        with _profile_lock:
            _profile_active = None
