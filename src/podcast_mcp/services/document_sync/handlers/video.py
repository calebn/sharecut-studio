from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    OverlayEditOutcome,
    ProgramEditOutcome,
    apply_add_overlay,
    apply_director_params,
    apply_move_overlay,
    apply_pin_edit,
    apply_program_mode,
    apply_remove_overlay,
    apply_update_overlay,
)


class ProgramEditReply(TypedDict):
    changed: bool
    switch_count: int
    summary: str
    shot_id: str | None
    history_head_id: str
    edit_head_id: str


class UnpinReply(ProgramEditReply):
    still_locked: list[str]


class OverlayEditReply(TypedDict):
    changed: bool
    overlay_id: str
    source_id: str | None
    history_head_id: str
    edit_head_id: str


def _reply(ws: ProjectWorkspace, outcome: ProgramEditOutcome) -> ProgramEditReply:
    return ProgramEditReply(
        changed=outcome.changed,
        switch_count=outcome.switch_count,
        summary=outcome.summary,
        shot_id=outcome.shot_id,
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
        lambda project: apply_pin_edit(project, "pin_shot", p),
        operation="pin_shot",
        params=p,
    )
    return _reply(ws, outcome)


def unpin_shots(ws: ProjectWorkspace, p: dict[str, Any]) -> UnpinReply:
    outcome = ws.mutate(
        "before unpin shots",
        "after unpin shots",
        lambda project: apply_pin_edit(project, "unpin_shots", p),
        operation="unpin_shots",
        params={k: v for k, v in p.items() if v is not None},
    )
    return UnpinReply(**_reply(ws, outcome), still_locked=list(outcome.still_locked))


def set_shot_angle(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before set shot angle",
        "after set shot angle",
        lambda project: apply_pin_edit(project, "set_shot_angle", p),
        operation="set_shot_angle",
        params=p,
    )
    return _reply(ws, outcome)


def mark_shots_reviewed(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before mark shots reviewed",
        "after mark shots reviewed",
        lambda project: apply_pin_edit(project, "mark_shots_reviewed", p),
        operation="mark_shots_reviewed",
        params={k: v for k, v in p.items() if v is not None},
    )
    return _reply(ws, outcome)


def _edit_overlay(
    ws: ProjectWorkspace,
    verb: str,
    edit: Callable[[EpisodeProject, Path, Mapping[str, Any]], OverlayEditOutcome],
    p: dict[str, Any],
) -> OverlayEditReply:
    outcome = ws.mutate(
        f"before {verb} overlay",
        f"after {verb} overlay",
        lambda project: edit(project, ws.path.parent, p),
        operation=f"{verb}_overlay",
        # The source keeps its path inside the project; the one asked for can name the host's disk.
        params={k: v for k, v in p.items() if v is not None and k != "media_path"},
    )
    return OverlayEditReply(
        changed=outcome.changed,
        overlay_id=outcome.overlay_id,
        source_id=outcome.source_id,
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    )


def add_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "add", apply_add_overlay, p)


def move_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "move", apply_move_overlay, p)


def trim_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "trim", apply_update_overlay, p)


def update_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "change", apply_update_overlay, p)


def remove_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "remove", apply_remove_overlay, p)
