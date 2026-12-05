"""One service over a review gate: status, brief, mark done, waive."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from podcast_mcp.edits.review_gate import ReviewGate, ReviewSource, check_gate_text_length
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app.workspace import ProjectWorkspace


class ReviewGateService:
    """``transactional`` stamps inside the workspace transaction and saves the project."""

    def __init__(
        self, workspace: ProjectWorkspace, gate: ReviewGate, *, transactional: bool = False
    ) -> None:
        self.ws = workspace
        self.gate = gate
        self.transactional = transactional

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
            lambda: self.gate.mark_done(self.ws.project, source=source, notes=notes),
            label=f"mark {self.gate.name} done",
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
            lambda: self.gate.mark_waived(self.ws.project, reason=reason, source=source),
            label=f"waive {self.gate.name}",
            before_write=before_write,
        )

    @staticmethod
    def check_notes(notes: str | None) -> None:
        check_gate_text_length(notes, subject="The notes are")

    def _stamp(
        self,
        write: Callable[[], Mapping[str, Any]],
        *,
        label: str | None = None,
        before_write: Callable[[], bool] | None = None,
    ) -> Mapping[str, Any]:
        if not self.transactional:
            self.ws.reload()
            if before_write is not None and not before_write():
                return {}
            return write()
        from podcast_mcp.services.document_sync import SkipSystemMutation, submit_system_mutation

        def _apply(_project: EpisodeProject) -> Mapping[str, Any]:
            if before_write is not None and not before_write():
                raise SkipSystemMutation({})
            return write()

        return submit_system_mutation(
            self.ws,
            label or f"{self.gate.name} review gate",
            _apply,
            mode="save",
            client_id=f"system:{self.gate.name}",
        )
