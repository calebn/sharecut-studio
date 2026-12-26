"""Bring ``mastered.wav`` up to date with the saved edit for a render that has to match it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.engines.play_audit import mix_gains
from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline import steps
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.config import run_defaults_for
from podcast_mcp.services.pipeline.mutation import submit_pipeline_save_merged
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.export_marker import merge_base_marker
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import render_cancel_scope, render_lock
from podcast_mcp.util.write_failure import is_disk_full

_MAX_PASSES = 3
_Taken = TypeVar("_Taken")


@contextmanager
def _mix_failure_said_plainly() -> Iterator[None]:
    try:
        yield
    except CodedFileNotFoundError as exc:
        raise CodedValueError(str(exc), code=exc.code) from exc
    except CalledProcessError as exc:
        if is_disk_full(exc):
            raise
        raise CodedValueError("The episode's audio could not be mixed.", code="mix_failed") from exc
    except FileNotFoundError as exc:
        raise CodedValueError(
            "A track's recording is missing, so the episode can't be mixed.", code="missing_media"
        ) from exc


class NoAudibleTrackError(CodedValueError):
    """Every track is muted or empty, so there is nothing to master."""

    code = "missing_media"


def changed_while_mixing() -> CodedValueError:
    return CodedValueError(
        "The episode kept changing while its audio was mixed. Try again.", code="project_changed"
    )


def master_under_lock(project: EpisodeProject, defaults: dict[str, Any]) -> Path:
    """``mastered.wav`` of ``project``, for a caller that holds the render and project locks.

    The caller saves the project: no edit can land while it holds those locks.
    """
    if not mix_gains(project):
        raise NoAudibleTrackError("The episode has no audible track to mix.")
    with _mix_failure_said_plainly():
        return steps.ensure_current_master(project, defaults)


def refresh_master(
    ws: ProjectWorkspace,
    take: Callable[[Path], _Taken],
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> _Taken:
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
            if steps.master_is_current(ws.project, defaults):
                return take(steps.ensure_current_master(ws.project, defaults))
            edit = ws.project.history.edit_head_id()
            try:
                with _mix_failure_said_plainly():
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
    raise changed_while_mixing()
