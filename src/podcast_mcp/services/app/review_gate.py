"""One service over a review gate: status, brief, mark done, waive."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from podcast_mcp.edits.review_gate import (
    ReviewGate,
    ReviewSource,
    ReviewStatus,
    check_gate_text_length,
    check_stamp_text,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.history import STAMP_OPERATION
from podcast_mcp.services.app.workspace import ProjectWorkspace


class ReviewGateService:
    """A done or waive is one History step, which the person or assistant who made it wrote."""

    def __init__(self, workspace: ProjectWorkspace, gate: ReviewGate) -> None:
        self.ws = workspace
        self.gate = gate
        self.history_head_id: str | None = None
        """The History step of the last done or waive; None when it changed nothing."""

    def status(self) -> Mapping[str, Any]:
        self.ws.reload()
        return self.gate.report(self.ws.project, self.ws.effective_config())

    def brief(self) -> Mapping[str, Any]:
        self.ws.reload()
        return self.gate.brief(self.ws.project, self.ws.effective_config())

    def mark_done(
        self, *, notes: str | None = None, source: ReviewSource = "cli"
    ) -> Mapping[str, Any]:
        self.check_notes(notes)
        return self._stamp(
            lambda project: self.gate.mark_done(project, source=source, notes=notes),
            status="done",
            label=self.stamp_label(self.gate.name, "done"),
        )

    def waive(
        self,
        *,
        reason: str,
        source: ReviewSource = "cli",
        before_write: Callable[[], bool] | None = None,
    ) -> Mapping[str, Any]:
        check_gate_text_length(reason, subject="The reason is")
        return self._stamp(
            lambda project: self.gate.mark_waived(project, reason=reason, source=source),
            status="waived",
            label=self.stamp_label(self.gate.name, "waived"),
            before_write=before_write,
        )

    def stamp_payload(
        self, status: ReviewStatus, text: str | None, *, expected_fingerprint: str | None = None
    ) -> Mapping[str, Any]:
        """The ``StampReviewGate`` payload for this gate, pinned to what the caller reviewed."""
        check_stamp_text(self.gate.name, status, text)
        self.ws.reload()
        project = self.ws.project
        return {
            "gate": self.gate.name,
            "status": status,
            "text": text,
            "expected_fingerprint": (
                expected_fingerprint
                if expected_fingerprint is not None
                else self.gate.fingerprint(project)
            ),
            **self._plan_pin(project),
        }

    def _plan_pin(self, _project: EpisodeProject) -> Mapping[str, Any]:
        return {}

    @staticmethod
    def stamp_label(gate: str, status: ReviewStatus) -> str:
        """What the History step of a done or waive is called, after "before " or "after "."""
        return f"mark {gate} done" if status == "done" else f"waive {gate}"

    @staticmethod
    def check_notes(notes: str | None) -> None:
        check_gate_text_length(notes, subject="The notes are")

    def _stamp(
        self,
        write: Callable[[EpisodeProject], Mapping[str, Any]],
        *,
        status: ReviewStatus,
        label: str,
        before_write: Callable[[], bool] | None = None,
    ) -> Mapping[str, Any]:
        """Run ``write`` as one History step; ``{}`` when ``before_write`` says no."""
        from podcast_mcp.services.document_sync import (
            SkipSystemMutation,
            SystemHistorySpec,
            submit_system_mutation,
        )

        changed = False

        def _apply(project: EpisodeProject) -> Mapping[str, Any]:
            if before_write is not None and not before_write():
                raise SkipSystemMutation({})
            held = project.setup
            record = write(project)
            if project.setup is held:
                raise SkipSystemMutation(record)
            nonlocal changed
            changed = True
            return record

        self.history_head_id = None
        record = submit_system_mutation(
            self.ws,
            label,
            _apply,
            client_id=f"system:{self.gate.name}",
            history=SystemHistorySpec(
                operation=STAMP_OPERATION, params={"gate": self.gate.name, "status": status}
            ),
        )
        if changed:
            self.history_head_id = self.ws.project.history.head_id()
        return record
