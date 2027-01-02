"""The review and ShareCut Studio project views of a share link."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models.history import StepOwners
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.frozen_view import (
    LIVE_COMMENTS,
    LIVE_HISTORY,
    frozen_comments_for_share,
    frozen_document_snapshot,
    frozen_projection,
    frozen_snapshot_for,
    served_version_id,
)
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share_access import open_share_workspace, require_share_cap
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_VIEW,
    GuestWords,
    guest_mode,
    share_author,
)
from podcast_mcp.services.collaboration.share_sanitize import (
    _with_viewer_flags,
    guest_words,
    sanitize_guest_project_view,
)
from podcast_mcp.services.document_sync import (
    ViewProjection,
    document_poll_meta,
    edit_commands_allowed,
    parse_view_projection,
)
from podcast_mcp.util.workspace_admission import operation, project_ref


def share_project_view(token: str) -> _sr.ShareProjectView:
    row, ws = open_share_workspace(token, to_read=True)
    project = ws.project
    vid = row["review_version_id"]
    ver = get_version(project, vid)
    ver_dump = ver.model_dump()
    pinned = not row.get("follow_latest")
    newest = project.review.active_version_id
    newer: _sr.GuestNewerVersion | None = None
    if pinned and newest and newest != vid:
        try:
            newer_ver = get_version(project, newest)
            newer = {"id": newer_ver.id, "label": newer_ver.label}
        except KeyError:
            newer = None
    ver_dump.pop("object_store_key", None)
    ver_dump.pop("object_store_uploaded_at", None)
    duration = timeline_duration_sec(project)
    frozen = frozen_snapshot_for(row, ws)
    if frozen is not None:
        duration = float(frozen["view"]["timeline_duration_sec"])
    from podcast_mcp.util.video_gate import video_enabled

    caps = list(row.get("capabilities") or [])
    out: dict[str, Any] = {
        "mode": "review",
        "guest_mode": guest_mode(caps),
        "reads_transcript_words": guest_words(caps) is not GuestWords.NONE,
        "video_enabled": video_enabled(),
        "token": token,
        "author": share_author(row),
        "meta": {"name": project.meta.name},
        "timeline_duration_sec": float(duration),
        "review_version": cast(_sr.GuestReviewVersion, ver_dump),
        "frozen_review_view": frozen is not None,
        "link_follows_latest": not pinned,
        "newer_version": newer,
        "comments": frozen_comments_for_share(row, ws, _sp.snapshot_for_share(row, ws)),
        "tracks": [],
        "capabilities": caps,
    }
    from podcast_mcp.services.collaboration.live_approval import LiveApprovalService
    from podcast_mcp.services.collaboration.review import attach_guest_review_picture

    live_approval = LiveApprovalService.guest_status_for_view(row, ws)
    if live_approval is not None:
        out["live_approval"] = live_approval
    attach_guest_review_picture(out, ws, row)
    return cast(_sr.ShareProjectView, _sp.apply_pause_to_project_view(row, ws, out, frozen=frozen))


def share_daw_project_view(token: str, *, phase: str | None = None) -> Mapping[str, Any]:
    """ShareCut Studio ProjectView for guests with the ``view`` capability."""
    from podcast_mcp.services.document_sync import dump_projection_locked

    row, ws = require_share_cap(token, CAP_VIEW, to_read=True)
    projection = parse_view_projection(phase)
    frozen = _sp.snapshot_for_share(row, ws)
    if frozen is not None:
        dumped, owners = _frozen_project_view(row, ws, frozen, projection)
    else:
        dumped, owners = dump_projection_locked(ws, projection=projection.value, audience="guest")
    view = sanitize_guest_project_view(
        dumped, cut_words=edit_commands_allowed(row.get("capabilities"))
    )
    if "history" in view:
        return {**view, "history": _with_viewer_flags(view["history"], owners, share_author(row))}
    return view


def _frozen_project_view(
    row: Mapping[str, Any], ws: ProjectWorkspace, frozen: Mapping[str, Any], projection: Any
) -> tuple[Mapping[str, Any], StepOwners]:
    """The frozen slice for *projection*, plus the live comments and history head it keeps."""
    from podcast_mcp.services.document import HistoryService
    from podcast_mcp.services.document_sync import document_submit_lock

    dumped = dict(frozen_projection(frozen, projection))
    owners = StepOwners(None, None)
    if projection not in LIVE_COMMENTS:
        return dumped, owners
    with operation(project_ref(ws.project)), document_submit_lock(ws.project):
        ws.reload()
        if projection in LIVE_HISTORY:
            status = HistoryService(ws).status()
            dumped["history"] = {
                "cursor": status.cursor,
                "head_id": status.head_id,
                "can_undo": status.can_undo,
                "can_redo": status.can_redo,
                "entries": [],
                "groups": [],
                **frozen.get("head", {}),
            }
            owners = ws.history().step_owners(ws.project)
    dumped["comments"] = frozen_comments_for_share(row, ws, frozen)
    return dumped, owners


def frozen_guest_document_state(
    row: Mapping[str, Any], ws: ProjectWorkspace, svc: Any, projection: str
) -> Mapping[str, Any]:
    """``svc.guest_document_state`` with the frozen timeline in place of the live dump.

    A frozen guest reads only the live ``comments`` projection (sequence, comments and
    history head, so command sequencing and new comments work); the project or patch is
    the published one.
    """
    frozen = _sp.snapshot_for_share(row, ws)
    if frozen is None:
        return svc.guest_document_state(projection=projection)
    state = svc.guest_document_state(projection=ViewProjection.COMMENTS.value)
    comments = frozen_comments_for_share(row, ws, frozen)
    live = {**state["snapshot"], "comments": comments}
    return {
        **state,
        "snapshot": frozen_document_snapshot(
            frozen, projection, live, allowed_version_id=served_version_id(row, ws)
        ),
    }


def share_daw_meta(token: str) -> _sr.ShareDawMeta:
    """Poll meta for guest ShareCut Studio (mtime/size + document seq when readable; no filesystem path)."""
    _row, ws = require_share_cap(token, CAP_VIEW, to_read=True)
    return cast(_sr.ShareDawMeta, document_poll_meta(ws.path))
