"""Document-plane Deliver handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models.deliver_skip import DeliverSkipOutput
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    SetDeliverSkipResult,
    apply_deliver_skip,
    parse_deliver_skip_output,
)


def set_deliver_skip(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    target = parse_deliver_skip_output(str(p["output"]))
    skip = bool(p["skip"])
    verb = "skip" if skip else "include"

    def apply(project: EpisodeProject) -> list[DeliverSkipOutput]:
        return apply_deliver_skip(project, target, skip)

    deliver_skip = ws.mutate(
        f"before {verb} {target}",
        f"after {verb} {target}",
        apply,
        operation="set_deliver_skip",
        params={"output": target, "skip": skip},
    )
    return SetDeliverSkipResult(
        output=target,
        skipped=skip,
        deliver_skip=deliver_skip,
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    ).model_dump()
