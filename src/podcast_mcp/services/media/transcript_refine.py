"""Transcript refine status service - agent gate after precorrect."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.config.defaults import unsure_word_confidence
from podcast_mcp.edits.review_gate import ReviewSource, ReviewStatus
from podcast_mcp.edits.transcript_correct import list_low_confidence
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.services.app import ProjectWorkspace, ReviewGateService
from podcast_mcp.util.coded_error import CodedError


class TranscriptChangedSinceReviewError(CodedError, ValueError):
    """The transcript no longer matches the fingerprint the caller reviewed."""

    code = "transcript_changed"


class TranscriptGateMovedError(CodedError, ValueError):
    code = "transcript_gate_moved"


class TranscriptRefineService(ReviewGateService):
    def __init__(self, workspace: ProjectWorkspace) -> None:
        super().__init__(workspace, REFINE_GATE, transactional=True)

    def gate_status(self) -> Mapping[str, Any]:
        """Gate report plus how many words sit below the unsure-word line."""
        self.ws.reload()
        config = self.ws.effective_config()
        report = self.gate.report(self.ws.project, config)
        line = unsure_word_confidence(config)
        return {
            **report,
            "low_confidence_words": len(list_low_confidence(self.ws.project, line)),
            "low_confidence_threshold": line,
        }

    def stamp_payload(
        self, status: ReviewStatus, text: str | None, *, expected_fingerprint: str | None = None
    ) -> Mapping[str, Any]:
        payload = super().stamp_payload(status, text, expected_fingerprint=expected_fingerprint)
        self._require_unchanged(expected_fingerprint)
        return payload

    def mark_done(
        self,
        *,
        notes: str | None = None,
        source: ReviewSource = "cli",
        expected_fingerprint: str | None = None,
    ) -> Mapping[str, Any]:
        """Write refine-done; refuse if ``expected_fingerprint`` is not the transcript now."""
        self.check_notes(notes)

        def _check() -> bool:
            self._require_unchanged(expected_fingerprint)
            return True

        return self._stamp(
            lambda: self.gate.mark_done(self.ws.project, source=source, notes=notes),
            label="mark refine done",
            before_write=_check,
        )

    def mark_checked(
        self,
        *,
        notes: str | None = None,
        source: ReviewSource = "user",
        expected_fingerprint: str | None = None,
    ) -> Mapping[str, Any]:
        """Record refine-done once; a repeat while ``done`` still holds writes nothing.

        A waiver does not count: checking the transcript after "Cut anyway" is the
        stronger record, so it replaces the waiver. ``expected_fingerprint`` is checked
        first, even on a repeat. Returns :meth:`gate_status`.
        """
        self.check_notes(notes)

        def _should_write() -> bool:
            self._require_unchanged(expected_fingerprint)
            current = self.gate.report(self.ws.project, self.ws.effective_config())
            return not (current["clear"] and current["stored_status"] == "done")

        self._stamp(
            lambda: self.gate.mark_done(self.ws.project, source=source, notes=notes),
            label="mark refine checked",
            before_write=_should_write,
        )
        return self.gate_status()

    def waive_if_needed(
        self,
        *,
        reason: str,
        source: ReviewSource = "user",
    ) -> Mapping[str, Any]:
        """Record a waiver only while the gate is not clear; returns :meth:`gate_status`."""

        def _should_waive() -> bool:
            current = self.gate.report(self.ws.project, self.ws.effective_config())
            return not current["clear"]

        self.waive(reason=reason, source=source, before_write=_should_waive)
        return self.gate_status()

    def reopen(self, *, expected_status: str, expected_updated_at: str) -> Mapping[str, Any]:
        def _should_reopen() -> bool:
            stored = self.gate.load(self.ws.project) or {}
            status = stored.get("status", "pending")
            if status == "pending":
                return False
            if stored.get("source") != "user" or (status, stored.get("updated_at")) != (
                expected_status,
                expected_updated_at,
            ):
                raise TranscriptGateMovedError(
                    "The transcript check was changed since. Nothing was undone."
                )
            return True

        self._stamp(
            lambda: self.gate.mark_pending(
                self.ws.project, source="user", notes="Reopened from Undo"
            ),
            label="reopen refine gate",
            before_write=_should_reopen,
        )
        return self.gate_status()

    def _require_unchanged(self, expected_fingerprint: str | None) -> None:
        if expected_fingerprint is None:
            return
        if expected_fingerprint != self.gate.fingerprint(self.ws.project):
            raise TranscriptChangedSinceReviewError(
                "The transcript changed after you reviewed it. "
                "Review it again, then mark it checked."
            )
