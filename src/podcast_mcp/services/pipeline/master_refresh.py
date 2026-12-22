"""Bring ``mastered.wav`` up to date with the saved edit for a render that has to match it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from podcast_mcp.engines.play_audit import mix_gains
from podcast_mcp.pipeline import steps
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.config import run_defaults_for
from podcast_mcp.services.pipeline.mutation import submit_pipeline_save_merged
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import merge_base_marker
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import render_cancel_scope, render_lock

_MAX_PASSES = 3


class NoAudibleTrackError(CodedValueError):
    """Every track is muted or empty, so there is nothing to master."""

    code = "missing_media"


def refresh_master(
    ws: ProjectWorkspace,
    take: Callable[[Path], Path],
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> Path:
    """Make ``mastered.wav`` the mix of ``ws.project`` and return ``take(it)``.

    ``take`` runs under the render lock. Saving adopts an edit that landed while the mix was
    made, so the mix is made again until it is of the edit ``ws.project`` ends up with.
    """
    defaults = dict(run_defaults_for(ws.path))
    with (
        merge_base_marker(ws.project),
        render_cancel_scope(cancel_check),
        render_lock(ws.project),
    ):
        for _ in range(_MAX_PASSES):
            raise_if_cancel_requested(cancel_check)
            ws.checkpoint()
            if not mix_gains(ws.project):
                raise NoAudibleTrackError("The episode has no audible track to mix.")
            edit = ws.project.history.edit_head_id()
            try:
                mastered = steps.ensure_current_master(ws.project, defaults)
                settled = steps.master_is_current(ws.project, defaults)
                submit_pipeline_save_merged(ws, "master mix")
            except (steps.StemInputsChangedError, ProjectMergeConflict):
                continue
            # A stem that never reads fresh leaves the master unsettled for the same edit.
            if steps.master_is_current(ws.project, defaults) or (
                not settled and ws.project.history.edit_head_id() == edit
            ):
                return take(mastered)
    raise CodedValueError(
        "The episode kept changing while its audio was mixed. Try again.", code="project_changed"
    )
