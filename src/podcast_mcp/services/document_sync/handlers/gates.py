"""Document-plane review gate stamps."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE, current_plan_digest
from podcast_mcp.edits.review_gate import ReviewSource
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models.actor import writer_label
from podcast_mcp.project.history.session import run_pending_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.media import TranscriptChangedSinceReviewError
from podcast_mcp.util.atomic_json import write_bytes_atomic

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
    with ws.transaction() as project:
        if gate.fingerprint(project) != p["expected_fingerprint"]:
            raise _changed(p["gate"])
        if p["gate"] == "align" and current_plan_digest(project) != p["expected_plan_digest"]:
            raise DocumentConflictError(
                "The alignment plan changed after it was reviewed.", code="align_plan_changed"
            )
        path = gate.path(project)
        before = path.read_bytes() if path.exists() else None
        try:
            if p["status"] == "done":
                record = gate.mark_done(project, source=source, notes=p.get("text"))
            else:
                record = gate.mark_waived(project, reason=p.get("text") or "", source=source)
            run_pending_epilogue(project)
            ws.save()
        except BaseException:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                write_bytes_atomic(path, before)
            raise
    return record
