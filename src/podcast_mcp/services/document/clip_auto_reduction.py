"""Set clip auto_reduction under the project transaction, one history entry per command."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from podcast_mcp.edits.clip_auto_reduction import (
    ClipAutoReductionBaseline,
    require_clip_auto_reduction_baseline,
    set_clip_auto_reduction,
)
from podcast_mcp.edits.timeline_ops import change_summary
from podcast_mcp.services.app import ProjectWorkspace

Mutate = Callable[..., Mapping[str, Any]]


def apply_clip_auto_reduction(
    ws: ProjectWorkspace,
    mutate: Mutate,
    clip_id: str,
    auto_reduction: bool,
    expected: ClipAutoReductionBaseline | None,
) -> Mapping[str, Any]:
    """Verify the clip baseline and update ``clip.auto_reduction`` in one history entry."""
    with ws.transaction() as project:
        if expected is not None:
            require_clip_auto_reduction_baseline(project, clip_id, expected)
        return mutate(
            "set clip auto reduction",
            lambda p: set_clip_auto_reduction(p, clip_id, auto_reduction, change_summary),
            operation="set_clip_auto_reduction",
            params={
                "clip_id": clip_id,
                "auto_reduction": auto_reduction,
                **({"expected": asdict(expected)} if expected is not None else {}),
            },
        )
