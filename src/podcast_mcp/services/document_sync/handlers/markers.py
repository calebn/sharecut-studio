"""Document-plane chapter / social / envelope / suggest handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from podcast_mcp.edits.edit_reasons import (
    AGENT_SUGGEST_REASON,
    GUEST_SUGGEST_REASON,
    NL_CHAPTER_REASON,
    NL_DUCKING_REASON,
    NL_ENVELOPE_REASON,
)
from podcast_mcp.edits.envelopes import ENVELOPE_CHANGED_CODE, envelope_matches_baseline
from podcast_mcp.models import EditDecision
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService, EditService, TimelineService
from podcast_mcp.services.document_sync.ducking import check_plan_token, plan_ducking
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.results import (
    ApproveSocialClipsResult,
    DeleteSocialClipResult,
    ProposePendingOpResult,
    ProposeSocialClipsResult,
    RejectSocialClipsResult,
    SetEnvelopeResult,
)
from podcast_mcp.services.document_sync.reviewable import REVIEW_WAIVED
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedValueError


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
            "Select an existing track before retrying.",
            code="track_not_found",
        )
    if not envelope_matches_baseline(ws.project, track_id, p["expected_points"]):
        raise DocumentConflictError(
            f"Envelope on track {track_id!r} changed since this edit started, so the edit "
            "was not applied. Redo it against the current envelope.",
            code=ENVELOPE_CHANGED_CODE,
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
    author = p.get("_author")
    reason = str(p["reason"]) if p.get("reason") is not None else None
    if agent_slug_of(author) is not None and reason in (None, "", GUEST_SUGGEST_REASON):
        reason = AGENT_SUGGEST_REASON
    return EditService(ws).suggest_pending_edit(
        str(p["track_id"]),
        float(p["start"]),
        float(p["end"]),
        reason=reason,
        edit_type=str(p["edit_type"]) if p.get("edit_type") is not None else None,
        author=author,
    )


def _pending_op_result(
    decision: EditDecision,
    *,
    operation: Literal["propose_chapter", "propose_ducking", "propose_envelope"],
    op_type: Literal["add_chapter", "apply_ducking", "set_envelope"],
    applied: bool = False,
) -> ProposePendingOpResult:
    return {
        "decision_id": decision.id,
        "operation": operation,
        "type": op_type,
        "status": "applied" if applied else "pending_review",
        "pending": not applied,
        "decision": decision.model_dump(exclude={"bound_pad"}),
    }


def _waived(p: Mapping[str, Any]) -> bool:
    return p.get(REVIEW_WAIVED) is True


def _resolved_reason(p: Mapping[str, Any], default: str) -> str:
    reason = str(p.get("reason") or "").strip()
    return reason or default


def handle_propose_chapter(ws: ProjectWorkspace, p: dict[str, Any]) -> ProposePendingOpResult:
    decision = EditService(ws).propose_chapter(
        time=float(p["time"]),
        title=str(p["title"]),
        end=float(p["end"]) if p.get("end") is not None else None,
        url=str(p["url"]) if p.get("url") is not None else None,
        reason=_resolved_reason(p, NL_CHAPTER_REASON),
        author=p.get("_author"),
        apply_now=_waived(p),
    )
    out = _pending_op_result(
        decision, operation="propose_chapter", op_type="add_chapter", applied=_waived(p)
    )
    out["chapter"] = decision.chapter_proposal.model_dump() if decision.chapter_proposal else {}
    return out


def handle_propose_ducking(ws: ProjectWorkspace, p: dict[str, Any]) -> ProposePendingOpResult:
    options = {
        key: p[key]
        for key in (
            "attack_sec",
            "hold_sec",
            "release_sec",
            "min_gap_sec",
            "min_speech_sec",
            "expected_plan_token",
            "expected_points",
        )
        if p.get(key) is not None
    }
    try:
        decision = EditService(ws).propose_ducking(
            track_ids=p.get("track_ids"),
            dialogue_track_ids=p.get("dialogue_track_ids"),
            depth_db=p.get("depth_db"),
            reason=_resolved_reason(p, NL_DUCKING_REASON),
            author=p.get("_author"),
            apply_now=_waived(p),
            **options,
        )
    except CodedValueError as exc:
        if exc.code in {"document_conflict", ENVELOPE_CHANGED_CODE}:
            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
        raise
    proposal = decision.ducking_proposal
    out = _pending_op_result(
        decision, operation="propose_ducking", op_type="apply_ducking", applied=_waived(p)
    )
    out["plan_token"] = proposal.plan_token if proposal else None
    out["affected_tracks"] = list(proposal.target_track_ids) if proposal else []
    return out


def handle_propose_envelope(ws: ProjectWorkspace, p: dict[str, Any]) -> ProposePendingOpResult:
    track_id = str(p["track_id"])
    try:
        decision = EditService(ws).propose_envelope(
            track_id=track_id,
            points=list(p.get("points") or []),
            expected_points=p.get("expected_points"),
            reason=_resolved_reason(p, NL_ENVELOPE_REASON),
            author=p.get("_author"),
            apply_now=_waived(p),
        )
    except CodedValueError as exc:
        if exc.code in {ENVELOPE_CHANGED_CODE, "envelope_track_missing"}:
            code = exc.code if exc.code == ENVELOPE_CHANGED_CODE else "track_not_found"
            raise DocumentConflictError.wrapping(exc, code=code) from exc
        raise
    proposal = decision.envelope_proposal
    out = _pending_op_result(
        decision, operation="propose_envelope", op_type="set_envelope", applied=_waived(p)
    )
    out["track_id"] = track_id
    out["count"] = len(proposal.points) if proposal else 0
    return out
