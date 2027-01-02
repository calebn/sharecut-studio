"""Typed result and wire envelope shapes for ``podcast_mcp.services.document_sync.service``."""

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.models.history import StepOwners
from podcast_mcp.services.document_sync.handlers.comments import GuestRepeatReply
from podcast_mcp.services.session_sync import JournalCommandRow
from podcast_mcp.util.project_state import FileRevision


class DocumentFileWire(TypedDict):
    """Numeric project file revision stamp exposed in document snapshots and poll meta."""

    mtime_ns: int
    size: int


class DocumentHistoryWire(TypedDict):
    """Project history summary included in document snapshots."""

    cursor: int
    head_id: str
    edit_head_id: str
    can_undo: bool
    can_redo: bool
    groups: list[dict[str, Any]]
    snapshots: list[dict[str, Any]]
    entries: NotRequired[list[dict[str, Any]]]


class DocumentJournalSnapshot(TypedDict):
    """Compact snapshot row stored in ``document.db`` alongside each journaled command."""

    server_seq: int
    last_command_id: NotRequired[str]
    last_type: NotRequired[str]


class DocumentPollMeta(TypedDict):
    """Poll metadata returned by ``document_poll_meta``."""

    mtime_ns: int
    size: int
    server_seq: NotRequired[int]


class StoredConfirmationAsk(TypedDict, total=False):
    """Confirmation prompt extracted from a journaled command result on retry."""

    needs_confirmation: Any


class DocumentResyncSnapshot(TypedDict):
    """Resync marker emitted when a snapshot or delta cannot be materialized."""

    server_seq: int
    resync: Literal[True]


class DocumentCommentsSnapshot(TypedDict):
    """Comments + history wire snapshot without a project view dump."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWire
    file: NotRequired[DocumentFileWire]
    file_before: NotRequired[DocumentFileWire]
    state_token: str


class DocumentFullSnapshot(TypedDict):
    """Full or shell ``ProjectView`` snapshot with comments and history."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWire
    project: dict[str, Any]
    file: NotRequired[DocumentFileWire]
    file_before: NotRequired[DocumentFileWire]
    state_token: str


class DocumentPatchSnapshot(TypedDict):
    """Projected patch snapshot (e.g. ``detail``, ``clips``, ``fx``) with comments and history."""

    server_seq: int
    comments: list[dict[str, Any]]
    active_version_id: str | None
    history: DocumentHistoryWire
    patch: dict[str, Any]
    file: NotRequired[DocumentFileWire]
    file_before: NotRequired[DocumentFileWire]
    state_token: str


DocumentSnapshot = (
    DocumentCommentsSnapshot | DocumentFullSnapshot | DocumentPatchSnapshot | DocumentResyncSnapshot
)


class DocumentDeltaPayload(TypedDict):
    """Projection diff payload between two document sequence numbers."""

    base_seq: int
    base_token: str
    audience: str
    projection: str
    operations: list[dict[str, Any]]


class DocumentDeltaSnapshot(TypedDict):
    """Incremental delta snapshot emitted in ``Applied`` events."""

    server_seq: int
    file: NotRequired[DocumentFileWire]
    file_before: NotRequired[DocumentFileWire]
    active_version_id: NotRequired[str | None]
    state_token: NotRequired[str]
    delta: DocumentDeltaPayload


DocumentCommandSnapshot = DocumentSnapshot | DocumentDeltaSnapshot


class GuestDocumentState(TypedDict):
    """Guest document snapshot paired with history undo/redo ownership."""

    snapshot: DocumentSnapshot
    _history_owners: StepOwners


class DocumentAppliedEvent(TypedDict):
    """Document-plane ``Applied`` event returned by publish and cross-process head helpers."""

    type: Literal["Applied"]
    plane: Literal["document"]
    command: JournalCommandRow
    snapshot: DocumentCommandSnapshot
    server_seq: int


class DocumentDryRunCommandWire(TypedDict):
    """Command descriptor returned by dry-run or non-journaled conflict responses."""

    command_id: str
    client_id: str
    client_seq: int | None
    role: str
    type: str
    payload: dict[str, Any]
    server_seq: int


class DocumentReviewHeld(TypedDict):
    """One held edit reported in ``ApproveEdits`` / ``RejectEdits`` replies."""

    id: str
    label: str
    reason: str
    code: NotRequired[str]


class DocumentReviewResult(TypedDict):
    """Summary of edits approved or rejected by a document command."""

    count: int
    held: list[DocumentReviewHeld]
    approved_ids: NotRequired[list[str]]
    dropped_chapter_titles: NotRequired[list[str]]


class DocumentSplitPiece(TypedDict):
    """One new right-hand clip created by ``SplitAtTime``."""

    track_id: str
    clip_id: str


class DocumentSplitOutcome(TypedDict):
    """Outcome summary attached to ``SplitAtTime`` replies."""

    kind: Literal["split", "suggested"]
    times: list[float]
    pieces: NotRequired[list[DocumentSplitPiece]]


class DocumentDryRunReply(TypedDict):
    """Non-mutating dry-run or planned restore conflict reply from ``submit``."""

    ok: Literal[True]
    type: Literal["Applied"]
    command: DocumentDryRunCommandWire
    server_seq: int
    dry_run: NotRequired[Literal[True]]
    restore_conflicts: NotRequired[list[dict[str, Any]]]


class DocumentRetryReply(TypedDict):
    """Idempotent retry reply returned when a command already exists in ``document.db``."""

    ok: Literal[True]
    type: Literal["Applied"]
    command: JournalCommandRow
    snapshot: DocumentSnapshot
    server_seq: int
    idempotent: Literal[True]
    needs_confirmation: NotRequired[Any]
    review_result: NotRequired[DocumentReviewResult]
    split_outcome: NotRequired[DocumentSplitOutcome]
    outcome: NotRequired[Literal["held"]]
    proposal_ids: NotRequired[list[str]]


class DocumentSubmitAppliedReply(DocumentAppliedEvent):
    """Host reply returned when ``submit`` applies and journals a new command."""

    ok: Literal[True]
    history_head_id: str | None
    can_undo: NotRequired[bool]
    needs_confirmation: NotRequired[Any]
    restore_conflicts: NotRequired[list[dict[str, Any]]]
    review_result: NotRequired[DocumentReviewResult]
    split_outcome: NotRequired[DocumentSplitOutcome]
    guest_step: NotRequired[Literal[True]]
    invalidated_run: NotRequired[dict[str, Any]]
    outcome: NotRequired[Literal["held"]]
    proposal_ids: NotRequired[list[str]]


class GuestDocumentCommandWire(TypedDict):
    """Sanitized command descriptor returned on guest document replies."""

    type: str | None


class GuestDocumentSubmitReply(TypedDict):
    """Guest-sanitized reply returned by ``submit(..., audience="guest")``."""

    ok: Literal[True]
    type: Literal["Applied"]
    plane: NotRequired[Literal["document"]]
    command: GuestDocumentCommandWire
    snapshot: NotRequired[dict[str, Any]]
    server_seq: int
    idempotent: NotRequired[Literal[True]]
    dry_run: NotRequired[Literal[True]]
    history_head_id: NotRequired[str | None]
    needs_confirmation: NotRequired[Any]
    restore_conflicts: NotRequired[list[dict[str, Any]]]
    review_result: NotRequired[DocumentReviewResult]
    split_outcome: NotRequired[DocumentSplitOutcome]
    guest_step: NotRequired[Literal[True]]
    _history_owners: NotRequired[StepOwners]


DocumentSubmitResult = (
    DocumentSubmitAppliedReply
    | DocumentDryRunReply
    | DocumentRetryReply
    | GuestRepeatReply
    | GuestDocumentSubmitReply
)


def file_wire(revision: FileRevision | None) -> DocumentFileWire | None:
    """{mtime_ns, size} of the project JSON; must equal ``gui.poll_meta.project_meta``'s
    fields (pinned by ``test_document_snapshot_file_matches_project_meta``, #657)."""
    if revision is None:
        return None
    _dev, _ino, size, mtime_ns = revision
    return {"mtime_ns": mtime_ns, "size": size}
