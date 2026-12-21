"""Align accept status service - agent gate after conversation-clock align."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE, current_plan_digest
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace, ReviewGateService


class AlignAcceptService(ReviewGateService):
    def __init__(self, workspace: ProjectWorkspace) -> None:
        super().__init__(workspace, ALIGN_GATE)

    def _plan_pin(self, project: EpisodeProject) -> Mapping[str, Any]:
        return {"expected_plan_digest": current_plan_digest(project)}
