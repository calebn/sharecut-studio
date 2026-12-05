"""Shared system-mutation submission helper for ``services/record/*`` (#3115)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace

T = TypeVar("T")


def submit_record_mutation(
    ws: ProjectWorkspace,
    label: str,
    fn: Callable[[EpisodeProject], T],
    *,
    operation: str,
    params: dict[str, Any],
) -> T:
    """Apply an undoable record-session mutation through the document dispatcher."""
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    return submit_system_mutation(
        ws,
        label,
        fn,
        mode="mutate",
        client_id="system:record",
        projection="full",
        history=SystemHistorySpec(
            before=f"before {label}",
            after=f"after {label}",
            operation=operation,
            params=params,
        ),
    )
