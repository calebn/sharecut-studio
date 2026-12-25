"""Document-plane approval of an assistant's pipeline run: settle the item, run nothing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.project.history.session import run_pending_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError

NEEDS_STUDIO = "Open ShareCut Studio and approve it there, or reject it and run `podcast pipeline run` yourself."


def start_run(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Only the approved item's own job gets here; it runs the steps after this commits."""
    from podcast_mcp.services.document_sync.held_runs import owns_a_run

    if not owns_a_run():
        raise CodedValueError(NEEDS_STUDIO, code="approval_needs_studio")
    with ws.transaction() as project:
        run_pending_epilogue(project)
        ws.save()
    return {"steps": list(p["steps"])}
