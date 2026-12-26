"""Document-plane approval of an assistant's pipeline run, storage transfer or export:
settle the item, run nothing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.project.history.session import run_pending_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError

NEEDS_STUDIO = (
    "Open ShareCut Studio and approve it there, or reject it and run it yourself "
    "(`podcast pipeline run` or `podcast transcribe`)."
)


TRANSFER_NEEDS_STUDIO = (
    "Open ShareCut Studio and approve it there, or reject it and do it yourself "
    "(`podcast storage sync` or `podcast storage restore-local`)."
)

EXPORT_NEEDS_STUDIO = (
    "Open ShareCut Studio and approve it there, or reject it and export it yourself "
    "(`podcast pipeline export-audio`, for a Part with `--start --end --name --overwrite`; "
    "`podcast video export`, or `podcast video clip` for a clip)."
)


def _settle(ws: ProjectWorkspace, needs_studio: str) -> None:
    from podcast_mcp.services.document_sync.held_runs import owns_a_run

    if not owns_a_run():
        raise CodedValueError(needs_studio, code="approval_needs_studio")
    with ws.transaction() as project:
        run_pending_epilogue(project)
        ws.save()


def settle_run(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    _settle(ws, NEEDS_STUDIO)
    return {"steps": list(p["steps"])}


def settle_export(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    _settle(ws, EXPORT_NEEDS_STUDIO)
    return {"files": list(p["files"])}


def settle_transfer(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    _settle(ws, TRANSFER_NEEDS_STUDIO)
    return {"direction": p["direction"]}
