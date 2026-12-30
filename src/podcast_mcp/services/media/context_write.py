"""One change to the transcript settings the app keeps, as one History step."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Generic, NamedTuple, TypeVar

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace

T = TypeVar("T", bound=Mapping[str, Any])


@dataclass(frozen=True)
class ContextChange(Generic[T]):
    label: str
    """What the step is called, after "before " or "after "."""
    operation: str
    apply: Callable[[EpisodeProject], T]
    """Replaces ``project.setup`` only when a setting changes, and returns the reply."""


class Written(NamedTuple, Generic[T]):
    result: T
    history_head_id: str | None
    """The step the change made; None when it changed nothing."""


def write_context(ws: ProjectWorkspace, change: ContextChange[T]) -> Written[T]:
    """Run ``change`` under the project lock and record it, as the person or assistant calling."""
    from podcast_mcp.services.document_sync import (
        SkipSystemMutation,
        SystemHistorySpec,
        submit_system_mutation,
    )

    changed = False

    def _apply(project: EpisodeProject) -> T:
        nonlocal changed
        held = project.setup
        result = change.apply(project)
        if project.setup is held:
            raise SkipSystemMutation(result)
        changed = True
        return result

    result = submit_system_mutation(
        ws,
        change.label,
        _apply,
        client_id="system:context",
        history=SystemHistorySpec(operation=change.operation),
    )
    return Written(result, ws.project.history.head_id() if changed else None)
