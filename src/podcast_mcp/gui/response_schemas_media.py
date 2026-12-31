"""Pydantic response schemas for Studio segment, transcript, export, handoff, and waveform routes (#3123)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.gui.response_schemas import SegmentAddResultResponse
from podcast_mcp.gui.schemas import ExportSettingsEvidence
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.services.document import (
    AddStatus,
    DriftState,
    ExportedFileKind,
    SegmentFile,
    SegmentKind,
    TranscriptReplacementPreview,
    WaveformSnapWindow,
    WordTimingContext,
)
from podcast_mcp.services.jobs import JobSnapshot
from podcast_mcp.services.media import WaveformStatusResult


class SegmentDetailResponse(SegmentFile):
    """Healthy segment row in ``GET /api/segments`` and payload for ``GET /api/segments/{segment_id}``."""

    versions: list[int]


class DamagedSegmentRowResponse(BaseModel):
    """Unreadable segment row in ``GET /api/segments``."""

    id: str
    damaged: Literal[True]
    version: int
    problem: str
    code: str


SegmentListRowResponse = SegmentDetailResponse | DamagedSegmentRowResponse


class SegmentDriftRowResponse(BaseModel):
    """One ref row in ``GET /api/segments/drift``."""

    ref: SegmentRef
    state: DriftState
    library_version: int | None
    clips: list[str]
    code: str | None = None
    problem: str | None = None


class SegmentInsertChapterMoveResponse(BaseModel):
    """One shifted chapter in ``GET /api/segments/{segment_id}/insert-preview``."""

    model_config = ConfigDict(populate_by_name=True)

    title: str
    from_sec: float = Field(alias="from")
    to: float


class SegmentInsertCommentMoveResponse(BaseModel):
    """One shifted comment in ``GET /api/segments/{segment_id}/insert-preview``."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    from_sec: float = Field(alias="from")
    to: float


class SegmentUpdatePreviewResponse(BaseModel):
    """Wire payload for the read-only selected-clip segment update preview."""

    dry_run: Literal[True]
    clip_id: str
    track_id: str
    segment_id: str
    segment_name: str
    installed_version: int
    target_version: int
    installed_content_sha256: str
    target_content_sha256: str
    timeline_start: float
    duration_sec: float
    revision: str


class SegmentInsertPreviewResponse(BaseModel):
    """Wire payload for ``GET /api/segments/{segment_id}/insert-preview``."""

    dry_run: Literal[True]
    segment_id: str
    segment_version: int
    at: float
    duration_sec: float
    placement: Literal["ripple", "own_lane"] | None = None
    timeline_duration_before_sec: float
    timeline_duration_after_sec: float
    clips_moved: int
    clips_added: int
    clips_from_segment: int
    chapters_moved: list[SegmentInsertChapterMoveResponse]
    chapter_added: str | None
    chapter_skipped: str | None = None
    comments_moved: list[SegmentInsertCommentMoveResponse]
    pending_edits_moved: int
    tracks_added: list[str]
    tracks: dict[str, str]
    timeline_revision: str | None = None


class SegmentRemovedResponse(BaseModel):
    """Wire payload for ``DELETE /api/segments/{segment_id}``."""

    removed: str


class SegmentImportPreviewResponse(BaseModel):
    """Wire payload for ``POST /api/segments/import/preview``."""

    token: str
    name: str
    kind: SegmentKind
    duration_sec: float
    clip_count: int
    outcome: AddStatus
    version: int
    existing_id: str | None


class SegmentImportCancelResponse(BaseModel):
    """Wire payload for ``DELETE /api/segments/import/{staged_id}``."""

    cancelled: str


class TranscriptStaleTrackResponse(BaseModel):
    """One track whose recorded language differs from the requested language."""

    track_id: str
    name: str
    recorded: str


class TranscriptLanguageStatusResponse(BaseModel):
    """Wire payload for ``GET /api/transcript/language-status``."""

    language: str | None
    stale_tracks: list[TranscriptStaleTrackResponse]
    edited_stale_tracks: list[TranscriptStaleTrackResponse]


class TranscriptVocabularyResponse(BaseModel):
    """Wire payload for ``GET /api/transcript/vocabulary`` and ``PUT /api/transcript/vocabulary``."""

    terms: list[str]
    guest_names: list[str]
    show_title: str | None
    prompt_limit: int | None
    prompt_primer: str
    revision: str | None
    needs_retranscription: bool
    edited_tracks: list[str]


GlossaryMatchType = Literal["word", "homophone"]
GlossarySkipReasonLiteral = Literal[
    "unchanged",
    "case_or_punctuation_only",
    "no_letters",
    "too_long",
    "expands_itself",
    "common_word",
    "preserved",
    "already",
    "conflict",
    "list_full",
]


class GlossaryEntryResponse(BaseModel):
    id: str
    match: str
    replace: str
    match_type: GlossaryMatchType
    scope: Literal["episode"]
    added_at: str


class GlossaryListEntryResponse(GlossaryEntryResponse):
    active: bool


class GlossarySuggestionResponse(BaseModel):
    suggest: bool
    reason: GlossarySkipReasonLiteral | None
    already: bool
    entry: GlossaryEntryResponse | None
    occurrences: int
    scope: Literal["episode"]


class GlossaryAddResponse(BaseModel):
    added: bool
    already: bool
    entry: GlossaryEntryResponse
    message: str
    history_head_id: str | None = None


class GlossaryRemoveResponse(BaseModel):
    removed: bool
    entry: GlossaryEntryResponse | None
    history_head_id: str | None = None


class GlossaryListResponse(BaseModel):
    scope: Literal["episode"]
    entries: list[GlossaryListEntryResponse]
    limit: int


class PrecorrectReportUnavailableResponse(BaseModel):
    command_id: str
    report_id: str
    report_version: Literal[1]
    report_status: Literal["unavailable"]


class PrecorrectReportAvailableResponse(BaseModel):
    command_id: str
    report_id: str
    report_version: Literal[1]
    report_status: Literal["available"]
    applied: bool
    glossary_applied: int
    cross_track_applied: int
    speaker_ran: bool
    speaker_skipped_reason: str | None
    report_path: str | None
    report: dict[str, Any]


class TranscriptRefineWaiveResponse(BaseModel):
    """Wire payload for ``POST /api/transcript/refine/waive``."""

    status: Literal["waived"]
    updated_at: str
    source: str
    notes: str
    transcript_fingerprint: str
    history_head_id: str | None = None


class TranscriptPreviewTurnResponse(BaseModel):
    """One preview turn in ``POST /api/transcript/export``."""

    speaker: str
    start_sec: float
    text: str


class TranscriptExportFileResponse(BaseModel):
    """One written file entry in ``POST /api/transcript/export``."""

    format: str
    path: str
    name: str
    bytes: int
    language: str
    written: bool
    current: bool


class TranscriptExportResponse(BaseModel):
    """Wire payload for ``POST /api/transcript/export``."""

    language: str
    turns: int
    duration_sec: float
    preview: list[TranscriptPreviewTurnResponse]
    cue_sample: str | None
    files: list[TranscriptExportFileResponse]
    text: str | None


class DawExportFormatsResponse(BaseModel):
    """Wire payload for ``GET /api/export/daw/formats``."""

    rpp: str | None
    aaf: str | None
    sesx: str | None


class ExportedFileRowResponse(BaseModel):
    """One listed exported file in ``GET /api/export/files``."""

    id: str
    name: str
    kind: ExportedFileKind
    label: str
    bytes: int
    current: bool
    format: str | None = None
    exported_at: str | None = None
    ticket: str


class ExportArchiveInfoResponse(BaseModel):
    """Downloadable zip summary in ``GET /api/export/files``."""

    name: str
    count: int
    bytes: int
    ticket: str


class ExportFilesListResponse(BaseModel):
    """Wire payload for ``GET /api/export/files``."""

    files: list[ExportedFileRowResponse]
    archive: ExportArchiveInfoResponse | None
    last_exported_at: str | None = None
    folder: str | None = None


class ExportMasterQcStatusResponse(BaseModel):
    """Peak and loudness QC summary for ``GET /api/export/deliverables/status``."""

    target_integrated_lufs: float | None = None
    target_true_peak_db: float | None = None
    qc_true_peak_tolerance_db: float
    measured_integrated_lufs: float | None = None
    measured_true_peak_db: float | None = None
    too_loud: bool = False
    loudness_changed_lufs: float | None = None


class ExportDeliverablesStatusResponse(BaseModel):
    """Wire payload for ``GET /api/export/deliverables/status``."""

    exporting: bool
    marker_only_exporting: bool
    currency: Literal["running", "none", "unrecorded", "edited", "needs_redoing", "current"]
    export_id: str | None = None
    finished_at: str | None = None
    edit_head_id: str | None = None
    applied_settings: ExportSettingsEvidence | None = None
    configured_settings: ExportSettingsEvidence | None = None
    configured_unavailable_code: Literal["export_settings_unavailable"] | None = None
    master_qc: ExportMasterQcStatusResponse | None = None


class ExportJobStartedResponse(BaseModel):
    """Wire payload for the routes that start an export: bounce, deliverables and video renders."""

    job_id: str
    job: JobSnapshot


class ExportFileRevealResponse(BaseModel):
    """Wire payload for ``POST /api/export/files/reveal``."""

    revealed: bool


class ExportFileSaveCopyResponse(BaseModel):
    """Wire payload for ``POST /api/export/files/save-copy``."""

    saved: bool


class HandoffPingResponse(BaseModel):
    """Wire payload for ``GET /api/handoff/ping``."""

    instance: str
    protocol: int
    serves: bool
    mcp: bool
    version: str


class HandoffPageTokenResponse(BaseModel):
    """Wire payload for ``GET /api/handoff/page-token``."""

    instance: str
    session_token: str | None
    bind_host: str


class HandoffCancelResponse(BaseModel):
    """Wire payload for ``POST /api/handoff/cancel``."""

    ok: Literal[True]


class HandoffRecordInviteKeysResponse(BaseModel):
    """Wire payload for ``POST /api/handoff/record-invite-keys``."""

    ok: bool
    host_fingerprint: str | None = None
    link_secret: str | None = None
    code: str | None = None


__all__ = [
    "DamagedSegmentRowResponse",
    "DawExportFormatsResponse",
    "ExportArchiveInfoResponse",
    "ExportFileRevealResponse",
    "ExportFileSaveCopyResponse",
    "ExportFilesListResponse",
    "ExportJobStartedResponse",
    "ExportedFileRowResponse",
    "GlossaryAddResponse",
    "GlossaryEntryResponse",
    "GlossaryListEntryResponse",
    "GlossaryListResponse",
    "GlossaryRemoveResponse",
    "GlossarySuggestionResponse",
    "HandoffCancelResponse",
    "HandoffPageTokenResponse",
    "HandoffPingResponse",
    "HandoffRecordInviteKeysResponse",
    "SegmentAddResultResponse",
    "SegmentDetailResponse",
    "SegmentDriftRowResponse",
    "SegmentImportCancelResponse",
    "SegmentImportPreviewResponse",
    "SegmentInsertChapterMoveResponse",
    "SegmentInsertCommentMoveResponse",
    "SegmentInsertPreviewResponse",
    "SegmentListRowResponse",
    "SegmentRemovedResponse",
    "TranscriptExportFileResponse",
    "TranscriptExportResponse",
    "TranscriptLanguageStatusResponse",
    "TranscriptPreviewTurnResponse",
    "TranscriptRefineWaiveResponse",
    "TranscriptReplacementPreview",
    "TranscriptStaleTrackResponse",
    "TranscriptVocabularyResponse",
    "WaveformSnapWindow",
    "WaveformStatusResult",
    "WordTimingContext",
]
