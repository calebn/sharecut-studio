"""Name a History step whose only change is the episode's ``setup``."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject, HistoryEntry
from podcast_mcp.models.history import (
    CONTEXT_OPERATION,
    RUN_REVIEW_OPERATION,
    SETUP_OPERATION,
    ProjectStateSnapshot,
)
from podcast_mcp.project.store import history_snapshot_matches, read_history_snapshot

_RUN_SOURCES = frozenset({"align", "precorrect", "unattended"})
"""Sign-off sources that a run writes by itself."""


def setup_operation(
    project: EpisodeProject,
    head: HistoryEntry,
    state: ProjectStateSnapshot,
    operation: str | None,
) -> str | None:
    """``operation`` for the step from ``head`` to ``state``, decided by what changed.

    When only ``setup`` differs: ``RUN_REVIEW_OPERATION`` if a run reset or waived its own
    sign-offs and no transcript setting changed, else a step that edits no audio. Otherwise
    ``operation`` as given.
    """
    try:
        saved = read_history_snapshot(project, head)
    except (OSError, ValueError):
        return operation
    if saved.setup == state.setup or not history_snapshot_matches(
        project, head, state.model_copy(update={"setup": saved.setup})
    ):
        return operation
    settings_only = saved.setup.get("sign_offs") == state.setup.get("sign_offs")
    if saved.setup.get("context") == state.setup.get("context") and _runs_own(
        project, saved.setup, state.setup
    ):
        return RUN_REVIEW_OPERATION
    if (
        operation is not None
        and not HistoryEntry(
            id="", label="", snapshot_file="", operation=operation
        ).edits_the_episode
    ):
        return operation
    return CONTEXT_OPERATION if settings_only else SETUP_OPERATION


def _runs_own(project: EpisodeProject, before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether every changed sign-off was, and is, one a run wrote.

    A side that holds no record stands for the one an older build left beside the project.
    """
    old, new = before.get("sign_offs") or {}, after.get("sign_offs") or {}
    return all(
        record is None or record.get("source") in _RUN_SOURCES
        for gate in (REFINE_GATE, ALIGN_GATE)
        if old.get(gate.name) != new.get(gate.name)
        for record in (side.get(gate.name) or gate.older_record(project) for side in (old, new))
    )
