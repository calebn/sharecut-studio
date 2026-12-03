"""The render status report with the process-local pending flag of the background reconcile."""

from __future__ import annotations

from typing import cast

from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.edit_wire_results import RenderStatusReport


def render_status_with_pending(ws: ProjectWorkspace) -> RenderStatusReport:
    from podcast_mcp.services.pipeline import reconcile_pending

    report = render_status_report(ws.project, defaults=ws.effective_config())
    report["reconciliation"]["pending"] = reconcile_pending(ws.path)
    return cast(RenderStatusReport, report)
