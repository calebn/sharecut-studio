"""Typed result shapes for ``podcast_mcp.services.document_sync.handlers.edits``."""

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.edits.cut_speech import CutSpeechConfirmationResult


class HeldEditSummary(TypedDict):
    """Summary of one pending edit held during ``approve_edits``."""

    id: str
    label: str
    reason: str
    code: NotRequired[str]


class ApproveEditsCountResult(TypedDict):
    """Simple approval result when hold/skip reporting is disabled."""

    count: int
    dropped_chapter_titles: NotRequired[list[str]]


class ApproveEditsConfirmationResult(CutSpeechConfirmationResult):
    """Approval result held for interactive cut-speech confirmation."""

    unknown_ids: NotRequired[list[str]]


class ApproveEditsReportResult(TypedDict):
    """Detailed approval report when ``hold_blocked`` or ``skip_unsure`` is enabled."""

    count: int
    held: list[HeldEditSummary]
    unknown_ids: list[str]
    approved_ids: list[str]
    needs_confirmation: NotRequired[dict[str, Any]]
    confirm_ids: NotRequired[list[str]]
    dropped_chapter_titles: NotRequired[list[str]]


ApproveEditsResult = (
    ApproveEditsCountResult | ApproveEditsReportResult | ApproveEditsConfirmationResult
)


class RejectEditsResult(TypedDict):
    """Result of rejecting pending edit decisions."""

    count: int


class UpdatePendingEditResult(TypedDict):
    """Result of updating a pending edit decision's bounds or tracks."""

    edit: dict[str, Any]


class StageCutResult(TypedDict):
    """Empty ack returned by cut-staging handlers that persist pending edits."""


class StageTextMatchCutResult(TypedDict):
    """Result of staging text-match cut decisions."""

    edits: list[dict[str, Any]]
    unchanged: NotRequired[Literal[True]]


class ApplyAutoEditsResult(TypedDict):
    """Result of applying auto-approved pending edits."""

    operation: Literal["apply_auto_edits"]
    applied_count: int


class ApplyEditPlanResult(TypedDict):
    """Result of applying a batch edit plan."""

    operation: Literal["apply_edit_plan"]
    entries_added: int
    review_required: bool
    use_inaudible_opt: bool | None
