from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import FrameBox
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    TALK_LUFS,
    OverlayEditOutcome,
    ProgramEditOutcome,
    apply_add_overlay,
    apply_auto_frame_shots,
    apply_camera_follows,
    apply_camera_framing,
    apply_camera_label,
    apply_camera_wide,
    apply_captions,
    apply_colors,
    apply_director_params,
    apply_font,
    apply_move_overlay,
    apply_outputs,
    apply_pin_edit,
    apply_program_mode,
    apply_remove_overlay,
    apply_shot_framing,
    apply_update_overlay,
)

#: Of use while the edit is placed; History keeps what was done.
_READ_AT = ("times_head_id", "watched")


class ProgramEditReply(TypedDict):
    changed: bool
    switch_count: int
    summary: str
    shot_id: str | None
    #: Where that shot is: a pin goes with the edits made since its times were read.
    shot_start_sec: float | None
    shot_end_sec: float | None
    history_head_id: str
    edit_head_id: str


class UnpinReply(ProgramEditReply):
    still_locked: list[str]


class OverlayEditReply(TypedDict):
    changed: bool
    overlay_id: str
    source_id: str | None
    #: What to tell about the sound of b-roll.
    note: str | None
    history_head_id: str
    edit_head_id: str


class PictureEditReply(TypedDict):
    changed: bool
    history_head_id: str
    edit_head_id: str


def _reply(ws: ProjectWorkspace, outcome: ProgramEditOutcome) -> ProgramEditReply:
    shot = next((s for s in ws.project.timeline.program.shots if s.id == outcome.shot_id), None)
    return ProgramEditReply(
        changed=outcome.changed,
        switch_count=outcome.switch_count,
        summary=outcome.summary,
        shot_id=outcome.shot_id,
        shot_start_sec=shot.start if shot else None,
        shot_end_sec=shot.end if shot else None,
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


def set_camera_wide(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before wide camera",
        "after wide camera",
        lambda project: apply_camera_wide(project, p["camera_id"], p["wide"]),
        operation="set_camera_wide",
        params=p,
    )
    return _reply(ws, outcome)


def set_camera_follows(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before followed track",
        "after followed track",
        lambda project: apply_camera_follows(project, p["camera_id"], p["track_id"]),
        operation="set_camera_follows",
        params=p,
    )
    return _reply(ws, outcome)


def set_camera_label(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before camera name",
        "after camera name",
        lambda project: apply_camera_label(
            project, p["camera_id"], p["label"], instead_of=p.get("instead_of")
        ),
        operation="set_camera_label",
        params=p,
    )
    return _reply(ws, outcome)


def pin_shot(ws: ProjectWorkspace, p: dict[str, Any]) -> ProgramEditReply:
    outcome = ws.mutate(
        "before pin shot",
        "after pin shot",
        lambda project: apply_pin_edit(project, "pin_shot", p),
        operation="pin_shot",
        params={k: v for k, v in p.items() if k not in _READ_AT},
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
        params={
            k: v for k, v in p.items() if v is not None and k != "media_path" and k not in _READ_AT
        },
    )
    return OverlayEditReply(
        changed=outcome.changed,
        overlay_id=outcome.overlay_id,
        source_id=outcome.source_id,
        note=outcome.note,
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    )


def _talk_lufs(ws: ProjectWorkspace) -> float:
    """The level that Prepare gives the talk, which the sound of b-roll is not louder than."""
    return float((ws.effective_config().get("balance") or {}).get("dialogue_lufs", TALK_LUFS))


def add_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "add", partial(apply_add_overlay, talk_lufs=_talk_lufs(ws)), p)


def move_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "move", apply_move_overlay, p)


def trim_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "trim", partial(apply_update_overlay, talk_lufs=_talk_lufs(ws)), p)


def update_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "change", partial(apply_update_overlay, talk_lufs=_talk_lufs(ws)), p)


def remove_overlay(ws: ProjectWorkspace, p: dict[str, Any]) -> OverlayEditReply:
    return _edit_overlay(ws, "remove", apply_remove_overlay, p)


def _edit_picture(
    ws: ProjectWorkspace, what: str, edit: Callable[[EpisodeProject], bool], p: dict[str, Any]
) -> PictureEditReply:
    changed = ws.mutate(
        f"before set {what}",
        f"after set {what}",
        edit,
        operation=f"set_{what.replace(' ', '_')}",
        params={k: v for k, v in p.items() if v is not None},
    )
    return PictureEditReply(
        changed=changed,
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    )


def _box(p: dict[str, Any], key: str = "framing") -> FrameBox | None:
    return None if p.get(key) is None else FrameBox.model_validate(p[key])


def set_shot_framing(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    return _edit_picture(
        ws,
        "shot framing",
        lambda project: apply_shot_framing(
            project,
            p["shot_id"],
            _box(p),
            p.get("clear"),
            camera_id=p.get("camera_id"),
            instead_of=_box(p, "instead_of"),
        ),
        p,
    )


def set_camera_framing(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    return _edit_picture(
        ws,
        "camera framing",
        lambda project: apply_camera_framing(
            project, p["camera_id"], _box(p), p.get("clear"), instead_of=_box(p, "instead_of")
        ),
        p,
    )


class FoundCropsReply(PictureEditReply):
    #: Shots that changed since the faces were looked for, so they stay as they are.
    newer_shot_ids: list[str]


def auto_frame_shots(ws: ProjectWorkspace, p: dict[str, Any]) -> FoundCropsReply:
    saved = ws.mutate(
        "before auto-frame shots",
        "after auto-frame shots",
        lambda project: apply_auto_frame_shots(project, p),
        operation="auto_frame_shots",
        # The crops themselves are in the show.
        params={"aspect": p["aspect"], "shots": len(p.get("shots", ()))},
    )
    return FoundCropsReply(
        changed=saved.changed,
        newer_shot_ids=list(saved.newer_shot_ids),
        history_head_id=ws.project.history.head_id(),
        edit_head_id=ws.project.history.edit_head_id(),
    )


def set_captions(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    changes = {k: v for k, v in p.items() if v is not None}
    return _edit_picture(ws, "captions", lambda project: apply_captions(project, changes), p)


def set_video_colors(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    changes = {k: v for k, v in p.items() if k != "clear" and v is not None}
    return _edit_picture(ws, "video colors", lambda project: apply_colors(project, changes), p)


def set_video_font(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    return _edit_picture(ws, "video font", lambda project: apply_font(project, p["font"]), p)


def set_outputs(ws: ProjectWorkspace, p: dict[str, Any]) -> PictureEditReply:
    return _edit_picture(
        ws, "outputs", lambda project: apply_outputs(project, p.get("outputs", [])), p
    )
