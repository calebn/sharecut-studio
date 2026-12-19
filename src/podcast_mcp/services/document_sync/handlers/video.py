"""Document-plane Program director handlers."""

from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    ProgramEditOutcome,
    apply_director_params,
    apply_program_mode,
)


class ProgramEditReply(TypedDict):
    changed: bool
    switch_count: int
    summary: str
    history_head_id: str
    edit_head_id: str


def _reply(ws: ProjectWorkspace, outcome: ProgramEditOutcome) -> ProgramEditReply:
    return ProgramEditReply(
        changed=outcome.changed,
        switch_count=outcome.switch_count,
        summary=outcome.summary,
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    )


def set_program_mode(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    mode = p["mode"]
    outcome = ws.mutate(
        f"before director {mode}",
        f"after director {mode}",
        lambda project: apply_program_mode(project, mode),
        operation="set_program_mode",
        params={"mode": mode},
    )
    return _reply(ws, outcome)


def set_director_params(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    changes = {k: v for k, v in p.items() if v is not None}
    outcome = ws.mutate(
        "before director settings",
        "after director settings",
        lambda project: apply_director_params(project, changes),
        operation="set_director_params",
        params=changes,
    )
    return _reply(ws, outcome)
