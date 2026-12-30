from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from podcast_mcp.models import EditDecision, RestoreDebleed
from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG, agent_slug_of
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.policy import Gate, refuse_not_own
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

UNNAMED_AGENT_SLUGS = frozenset({DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG})
OWN_SOCIAL_CLIP_COMMANDS = frozenset(
    {
        "UpdateSocialClip",
        "UpdateSocialClipDetails",
        "RejectSocialClips",
        "DeleteSocialClip",
    }
)
OWN_CHECKED_COMMANDS = frozenset(
    {
        "UpdatePendingEdit",
        "RejectEdits",
        "UpdateComment",
        "DeleteComment",
        "RestoreAppliedEdit",
        "RenameSnapshot",
        "DeleteSnapshot",
        "RestoreClipBleed",
        *OWN_SOCIAL_CLIP_COMMANDS,
    }
)
OWN_STEP_COMMANDS = frozenset({"UndoHistory", "RedoHistory"})
AGENT_RANGE_REASON = "agent:range"


def _ids(payload: Mapping[str, Any], key: str) -> set[str]:
    raw = payload.get(key)
    if isinstance(raw, (list, tuple)):
        return {str(i) for i in raw}
    return set() if raw is None else {str(raw)}


def _snapshot_authors(payload: Mapping[str, Any], ws: ProjectWorkspace) -> list[str | None]:
    try:
        return [ws.history().find_snapshot(ws.project, str(payload.get("snapshot_id"))).author]
    except CodedValueError:
        return []


def _bleed_restore_authors(payload: Mapping[str, Any], ws: ProjectWorkspace) -> list[str | None]:
    target = payload.get("target")
    if not isinstance(target, Mapping):
        return [None]
    track = ws.project.track_by_id(str(target.get("track_id") or ""))
    if track is None or track.debleed is None:
        return [None]
    for record in reversed(ws.project.editorial.edit_log):
        inverse = record.inverse
        if isinstance(inverse, RestoreDebleed) and any(
            entry.track_id == track.id and entry.applied_debleed == track.debleed
            for entry in inverse.tracks
        ):
            return [record.applied_by]
    return [None]


def target_authors(
    command_type: str, payload: Mapping[str, Any], ws: ProjectWorkspace
) -> Iterable[tuple[str | None, str | None]]:
    """The author of each item that the command changes, with the item's id where it has one."""
    project = ws.project
    if command_type == "RestoreAppliedEdit":
        wanted = _ids(payload, "ids")
        return [(r.id, r.applied_by) for r in project.editorial.edit_log if r.id in wanted]
    if command_type == "RestoreClipBleed":
        return [(None, author) for author in _bleed_restore_authors(payload, ws)]
    if command_type in {"RenameSnapshot", "DeleteSnapshot"}:
        return [(None, author) for author in _snapshot_authors(payload, ws)]
    if command_type in OWN_SOCIAL_CLIP_COMMANDS:
        wanted = _ids(payload, "id") | _ids(payload, "ids")
        return [(c.id, c.author) for c in project.social_clip_candidates if c.id in wanted]
    if command_type in {"UpdatePendingEdit", "RejectEdits", "ApproveEdits"}:
        wanted = _ids(payload, "id") | _ids(payload, "ids")
        return [(e.id, e.author) for e in project.edit_decisions if e.id in wanted]
    wanted = _ids(payload, "comment_id")
    targeted = [c for c in project.comments if c.id in wanted]
    authors: list[tuple[str | None, str | None]] = [(c.id, c.author) for c in targeted]
    if command_type == "DeleteComment":
        authors += [(reply.id, reply.author) for c in targeted for reply in c.replies]
    return authors


def _plain_own_item(item: EditDecision) -> bool:
    return (
        item.command_proposal is None
        and item.exact_range is None
        and item.reason != AGENT_RANGE_REASON
        and item.queued_under == "off"
    )


def _owns_head_step(command_type: str, ws: ProjectWorkspace, mine: str) -> bool:
    owners = ws.history().step_owners(ws.project)
    return (owners.undo if command_type == "UndoHistory" else owners.redo) == mine


def authorize_own_targets(
    gate: Gate, command_type: str, payload: Mapping[str, Any], ws: ProjectWorkspace
) -> None:
    if gate.verdict is not Verdict.ALLOW_OWN:
        return
    mine = gate.edit_author
    unnamed = not gate.guest and agent_slug_of(mine) in UNNAMED_AGENT_SLUGS
    checked = command_type in OWN_CHECKED_COMMANDS | OWN_STEP_COMMANDS | {"ApproveEdits"}
    if mine is None or unnamed or not checked:
        refuse_not_own(gate)
    if command_type == "UpdateSocialClipDetails" and payload.get("approved") is not None:
        raise CodedPermissionError(
            "approving or unapproving social clips is the host's decision",
            code="actor_not_permitted",
        )
    if command_type in OWN_STEP_COMMANDS:
        if not _owns_head_step(command_type, ws, mine):
            refuse_not_own(gate)
        return
    project = ws.project
    others = [i for i, author in target_authors(command_type, payload, ws) if author != mine]
    if others:
        refuse_not_own(gate, [i for i in others if i is not None])
    if command_type in OWN_SOCIAL_CLIP_COMMANDS and any(
        clip.approved
        for clip in project.social_clip_candidates
        if clip.id in (_ids(payload, "id") | _ids(payload, "ids"))
    ):
        refuse_not_own(gate)
    if command_type == "ApproveEdits" and not all(
        _plain_own_item(e) for e in project.edit_decisions if e.id in _ids(payload, "ids")
    ):
        refuse_not_own(gate)
