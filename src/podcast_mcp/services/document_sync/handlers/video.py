from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    ProgramEditOutcome,
    apply_director_params,
    apply_program_mode,
)
from podcast_mcp.services.media.video_program import (
    apply_mark_shots_reviewed,
    apply_pin_shot,
    apply_set_shot_angle,
    apply_unpin_shots,
)


class ProgramEditReply(TypedDict):
    changed: bool
    switch_count: int
    summary: str
    history_head_id: str
    edit_head_id: str


class UnpinReply(ProgramEditReply):
    still_locked: list[str]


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


def pin_shot(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before pin shot",
        "after pin shot",
        lambda project: apply_pin_shot(project, p["cam"], p["start"], p["end"], p.get("also", [])),
        operation="pin_shot",
        params=p,
    )
    return _reply(ws, outcome)


def unpin_shots(ws: ProjectWorkspace, p: dict[str, Any]) -> UnpinReply:
    outcome = ws.mutate(
        "before unpin shots",
        "after unpin shots",
        lambda project: apply_unpin_shots(project, p.get("shot_ids"), p.get("start"), p.get("end")),
        operation="unpin_shots",
        params={k: v for k, v in p.items() if v is not None},
    )
    return UnpinReply(**_reply(ws, outcome), still_locked=list(outcome.still_locked))


def set_shot_angle(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before set shot angle",
        "after set shot angle",
        lambda project: apply_set_shot_angle(project, p["shot_id"], p["cam"], p.get("also", [])),
        operation="set_shot_angle",
        params=p,
    )
    return _reply(ws, outcome)


def mark_shots_reviewed(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before mark shots reviewed",
        "after mark shots reviewed",
        lambda project: apply_mark_shots_reviewed(project, p.get("shot_ids")),
        operation="mark_shots_reviewed",
        params={k: v for k, v in p.items() if v is not None},
    )
    return _reply(ws, outcome)
