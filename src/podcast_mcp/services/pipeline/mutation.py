"""Shared system-mutation submission helpers for ``services/pipeline/*`` (#3115)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline.run_dependencies import DependencyFacet
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.project_state import FileRevision

T = TypeVar("T")


def submit_pipeline_mutation(
    ws: ProjectWorkspace,
    label: str,
    fn: Callable[[EpisodeProject], T],
    *,
    before: str | None = None,
    after: str | None = None,
    operation: str | None = None,
    on_committed: Callable[[FileRevision | None], None] | None = None,
) -> T:
    """Apply an undoable pipeline mutation through the document dispatcher."""
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    return submit_system_mutation(
        ws,
        label,
        fn,
        mode="mutate",
        client_id="system:pipeline",
        projection="full",
        history=SystemHistorySpec(
            before=before or f"before {label}",
            after=after or f"after {label}",
            operation=operation,
        ),
        on_committed=on_committed,
    )


def submit_pipeline_save_merged(
    ws: ProjectWorkspace,
    label: str,
    *,
    history_label: str | None = None,
    required_facets: frozenset[DependencyFacet] | None = None,
) -> FileRevision | None:
    """Commit checkpointed in-memory pipeline changes through the document dispatcher."""
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    committed: list[FileRevision | None] = []
    history = (
        SystemHistorySpec(after=history_label, required_facets=required_facets)
        if history_label is not None or required_facets is not None
        else None
    )
    submit_system_mutation(
        ws,
        label,
        lambda _p: None,
        mode="save_merged",
        client_id="system:pipeline",
        projection="full",
        history=history,
        on_committed=committed.append,
    )
    return committed[0] if committed else None
