"""Typed result shapes for ``podcast_mcp.services.collaboration.guest_*``."""

from collections.abc import Mapping
from typing import NotRequired

from typing_extensions import TypedDict

from podcast_mcp.edits.review_gate import ReviewMode, ReviewStatus
from podcast_mcp.services.jobs import GuestJob


class GuestEditSegment(TypedDict):
    id: str | None
    track_id: str | None
    start: float
    end: float
    duration_sec: float
    reason: str | None
    applied: bool
    review_required: bool


class GuestMarkdownView(TypedDict):
    markdown: str


class GuestEditImpactView(TypedDict):
    total_removed_sec: float
    by_track_sec: Mapping[str, float]
    applied_count: int
    pending_review_count: int
    clip_count: int
    gap_count: int
    timeline_duration_sec: float
    segments: list[GuestEditSegment]
    segments_total: int


GuestEditImpactResult = GuestMarkdownView | GuestEditImpactView


class GuestSocialClipCandidate(TypedDict):
    id: str | None
    track_id: str | None
    start: float
    end: float
    score: float
    reasons: list[str | None]
    title_suggestion: str | None
    caption_suggestion: str | None
    transcript_excerpt: str | None
    speaker: str | None
    review_required: bool
    approved: bool
    exported: bool


class GuestSocialClipsView(TypedDict):
    clips: list[GuestSocialClipCandidate]
    total: int


class GuestJobEnvelope(TypedDict):
    job: GuestJob


class GuestLaneMuteRegion(TypedDict):
    start_s: float
    end_s: float
    fade_out_ms: int
    fade_in_ms: int


class GuestMoveLaneSpanResult(TypedDict):
    from_lane: str
    to_lane: str
    source_start: float
    source_end: float
    mute_region: GuestLaneMuteRegion
    words_moved: int
    history_head_id: str | None


class GuestVocabularyView(TypedDict):
    terms: list[str]
    guest_names: list[str]
    prompt_limit: int | None
    revision: str | None
    needs_retranscription: bool


class GuestRefineView(TypedDict):
    status: ReviewStatus
    clear: bool
    stale: bool
    mode: ReviewMode
    fingerprint: str
    source: str | None
    notes: str
    updated_at: str | None
    hint: str | None
    low_confidence_words: int
    low_confidence_threshold: float


class GuestTranscriptPreviewTurn(TypedDict):
    speaker: str
    start_sec: float
    text: str


class GuestExportFileEntry(TypedDict):
    format: str
    name: str
    bytes: int
    language: str
    written: bool
    current: bool


class GuestExportTranscriptView(TypedDict):
    language: str
    turns: int
    duration_sec: float
    preview: list[GuestTranscriptPreviewTurn]
    cue_sample: str | None
    files: list[GuestExportFileEntry]
    text: str | None


class GuestDeliverOutputRow(TypedDict):
    id: str
    title: str
    need: str
    state: str
    status: str
    skipped: bool
    holds_nothing: bool | None


class GuestDeliverStatusView(TypedDict):
    rows: list[GuestDeliverOutputRow]
    deliver_skip: list[str]
    next: str | None


class GuestExportedFileRow(TypedDict):
    id: str
    name: str
    kind: str
    label: str
    bytes: int
    current: bool
    format: str | None
    downloadable: NotRequired[bool]


class GuestExportArchiveInfo(TypedDict):
    name: str
    count: int
    bytes: int


class GuestExportFilesView(TypedDict):
    files: list[GuestExportedFileRow]
    archive: GuestExportArchiveInfo | None
    last_exported_at: str | None
    exporting: bool
    guest_render: bool
    revision: NotRequired[str | None]


class GuestExportFilesRevisionView(TypedDict):
    revision: str


GuestExportFilesResult = GuestExportFilesView | GuestExportFilesRevisionView
