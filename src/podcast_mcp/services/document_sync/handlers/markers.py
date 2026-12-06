"""Document-plane chapter / social / envelope / suggest handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.envelopes import envelope_matches_baseline
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService, EditService, TimelineService
from podcast_mcp.services.document_sync.ducking import check_plan_token, plan_ducking
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.results import (
    ApproveSocialClipsResult,
    DeleteSocialClipResult,
    ProposeSocialClipsResult,
    RejectSocialClipsResult,
    SetEnvelopeResult,
)
from podcast_mcp.services.pipeline import PipelineService


def add_chapter(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).add_chapter(float(p["time"]), str(p["title"])).model_dump()


def update_chapter(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TimelineService(ws)
        .update_chapter(
            float(p["old_time"]),
            str(p["old_title"]),
            time=float(p["time"]),
            title=str(p["title"]),
        )
        .model_dump()
    )


def delete_chapter(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return TimelineService(ws).delete_chapter(float(p["time"]), str(p["title"])).model_dump()


def add_social_clip(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    clip = ClipService(ws).add_manual(
        track_id=str(p["track_id"]),
        start=float(p["start"]),
        end=float(p["end"]),
        title=str(p["title"]) if p.get("title") is not None else None,
    )
    return clip.model_dump()


def propose_social_clips(ws: ProjectWorkspace, p: dict[str, Any]) -> ProposeSocialClipsResult:
    clips = ClipService(ws).propose(
        platform=str(p["platform"]) if p.get("platform") is not None else None,
        max_clips=int(p["max_clips"]) if p.get("max_clips") is not None else None,
    )
    return {"proposed": len(clips), "ids": [c.id for c in clips]}


def approve_social_clips(ws: ProjectWorkspace, p: dict[str, Any]) -> ApproveSocialClipsResult:
    ids = [str(clip_id) for clip_id in p["ids"]]
    approved = ClipService(ws).approve(ids)
    return {"approved": approved, "ids": ids}


def reject_social_clips(ws: ProjectWorkspace, p: dict[str, Any]) -> RejectSocialClipsResult:
    ids = [str(clip_id) for clip_id in p["ids"]]
    rejected = ClipService(ws).reject(ids)
    return {"rejected": rejected, "ids": ids}


def update_social_clip(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    clip = ClipService(ws).update_times(
        str(p["id"]),
        start=float(p["start"]),
        end=float(p["end"]),
    )
    return clip.model_dump()


def update_social_clip_details(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    clip = ClipService(ws).update_details(
        str(p["id"]),
        title=str(p["title"]) if p.get("title") is not None else None,
        approved=bool(p["approved"]) if p.get("approved") is not None else None,
    )
    return clip.model_dump()


def delete_social_clip(ws: ProjectWorkspace, p: dict[str, Any]) -> DeleteSocialClipResult:
    clip_id = str(p["id"])
    n = ClipService(ws).reject([clip_id])
    return {"deleted": n, "id": clip_id}


def _mutate_envelopes(
    ws: ProjectWorkspace,
    envelopes: Mapping[str, list[dict[str, Any]]],
    *,
    operation: str | None = None,
    label: str = "set envelope",
) -> Mapping[str, int]:
    return ws.mutate(
        f"before {label}",
        f"after {label} {', '.join(envelopes)}",
        lambda p: PipelineService.apply_envelopes(p, envelopes),
        operation=operation,
    )


def set_envelope(ws: ProjectWorkspace, p: dict[str, Any]) -> SetEnvelopeResult:
    """Replace the volume envelope only if ``expected_points`` is still current.

    Runs inside ``ProjectWorkspace.transaction()`` (from ``DocumentSyncService.submit``),
    so no writer in any process commits between this check and the mutation.
    A conflict raises before mutation, history, or the command log.
    """
    track_id = str(p["track_id"])
    ws.reload()
    if ws.project.track_by_id(track_id) is None:
        raise DocumentConflictError(
            f"Volume envelope track {track_id!r} no longer exists. "
            "Select an existing track before retrying."
        )
    if not envelope_matches_baseline(ws.project, track_id, p["expected_points"]):
        raise DocumentConflictError(
            f"Envelope on track {track_id!r} changed since this edit started, so the edit "
            "was not applied. Redo it against the current envelope."
        )
    points = list(p.get("points") or [])
    n = _mutate_envelopes(ws, {track_id: points})[track_id]
    return {"track_id": track_id, "count": n}


def plan_ducking_dry_run(ws: ProjectWorkspace, p: Mapping[str, Any]) -> Mapping[str, Any]:
    ws.reload()
    plans = plan_ducking(ws.project, p, ws.effective_config())
    return {
        **plans.result(with_points=bool(p.get("include_points", True))),
        "dry_run": True,
        "applied": False,
    }


def preview_apply_ducking(ws: ProjectWorkspace, p: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the ducking dry-run plan when ``dry_run`` is true, else ``None``."""
    return plan_ducking_dry_run(ws, p) if p.get("dry_run") else None


def apply_ducking(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    if p.get("dry_run"):
        return plan_ducking_dry_run(ws, p)
    ws.reload()
    plans = plan_ducking(ws.project, p, ws.effective_config())
    check_plan_token(plans, p.get("expected_plan_token"))
    applied = plans.changed
    if applied:
        _mutate_envelopes(
            ws,
            {t.track_id: [pt._asdict() for pt in t.plan.points] for t in plans.tracks if t.changed},
            operation="apply_ducking",
            label="apply ducking",
        )
    return {**plans.result(with_points=False), "dry_run": False, "applied": applied}


def suggest_pending_edit(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return EditService(ws).suggest_pending_edit(
        str(p["track_id"]),
        float(p["start"]),
        float(p["end"]),
        reason=str(p["reason"]) if p.get("reason") is not None else None,
        edit_type=str(p["edit_type"]) if p.get("edit_type") is not None else None,
        author=p.get("_author"),
    )
