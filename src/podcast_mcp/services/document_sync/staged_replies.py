"""What a staging handler tells the caller: applied now, or waiting for the host."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from podcast_mcp.models import EditDecision
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.edit_handler_results import StageCutResult
from podcast_mcp.services.document_sync.reviewable import REVIEW_WAIVED


def apply_now(p: dict[str, Any]) -> bool:
    return p.get(REVIEW_WAIVED) is True


def staged_reply(ws: ProjectWorkspace, decisions: Iterable[EditDecision]) -> StageCutResult:
    ids = list(dict.fromkeys(d.id for d in decisions))  # overlapping cuts became one
    waiting = {e.id for e in ws.project.edit_decisions}
    if waiting.intersection(ids):
        return {"status": "pending_host_approval", "edit_ids": ids}
    return {"status": "applied", "edit_ids": ids}
