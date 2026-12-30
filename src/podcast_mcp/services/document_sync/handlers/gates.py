"""Document-plane review gate stamps."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE, current_plan_digest
from podcast_mcp.edits.review_gate import ReviewSource
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import writer_label
from podcast_mcp.models.history import STAMP_OPERATION
from podcast_mcp.project.history.session import is_settling, settle_without_step
from podcast_mcp.services.app import ProjectWorkspace, ReviewGateService
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.media import TranscriptChangedSinceReviewError

GATES = {"refine": REFINE_GATE, "align": ALIGN_GATE}


def _changed(gate: str) -> DocumentConflictError:
    if gate == "refine":
        return DocumentConflictError.wrapping(
            TranscriptChangedSinceReviewError(
                "The transcript changed after you reviewed it. Review it again, then mark it checked."
            ),
            code="transcript_changed",
        )
    return DocumentConflictError(
        "The alignment changed after it was reviewed.", code="alignment_changed"
    )


def stamp_review_gate(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    gate = GATES[p["gate"]]
    source: ReviewSource = writer_label("mcp")

    def stamp(project: EpisodeProject) -> Mapping[str, Any]:
        if p["status"] == "done":
            return gate.mark_done(project, source=source, notes=p.get("text"))
        return gate.mark_waived(project, reason=p.get("text") or "", source=source)

    with ws.transaction() as project:
        if gate.fingerprint(project) != p["expected_fingerprint"]:
            raise _changed(p["gate"])
        if p["gate"] == "align" and current_plan_digest(project) != p["expected_plan_digest"]:
            raise DocumentConflictError(
                "The alignment plan changed after it was reviewed.", code="align_plan_changed"
            )
        probe = project.model_copy()
        record = stamp(probe)
        if probe.setup is project.setup:
            if is_settling():
                settle_without_step(project)
                ws.save()
            return record
        label = ReviewGateService.stamp_label(gate.name, p["status"])
        return ws.mutate(
            f"before {label}",
            f"after {label}",
            stamp,
            operation=STAMP_OPERATION,
            params={"gate": p["gate"], "status": p["status"]},
        )
