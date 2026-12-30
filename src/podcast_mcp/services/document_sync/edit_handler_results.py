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
    """Result of rejecting pending edit decisions; ``unknown_ids`` name no pending edit."""

    count: int
    unknown_ids: list[str]


class UpdatePendingEditResult(TypedDict):
    """Result of updating a pending edit decision's bounds or tracks."""

    edit: dict[str, Any]


class StageCutResult(TypedDict):
    """Whether a staged cut applied in the same step or waits for the host."""

    status: Literal["applied", "pending_host_approval"]
    edit_ids: list[str]


class StageIndexedCutResult(StageCutResult):
    """A staged cut that was named by index, with the words found there."""

    text: str


class StageTextMatchCutResult(TypedDict):
    """Result of staging text-match cut decisions."""

    edits: list[dict[str, Any]]
    unchanged: NotRequired[Literal[True]]
    status: NotRequired[Literal["applied", "pending_host_approval"]]
    edit_ids: NotRequired[list[str]]


class ApplyAutoEditsResult(TypedDict):
    """Result of applying auto-approved pending edits."""

    operation: Literal["apply_auto_edits"]
    applied_count: int


class ApplyEditPlanResult(TypedDict):
    """Result of applying a batch edit plan."""

    operation: Literal["apply_edit_plan"]
    entries_added: int
    status: Literal["applied", "pending_host_approval"]
    edit_ids: list[str]
    review_required: bool
    use_inaudible_opt: bool | None
