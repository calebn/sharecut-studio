"""Pydantic response schemas for Studio project projections and guest review share routes (#3123)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, RootModel

from podcast_mcp.gui.response_schemas import (
    BoundaryContext,
    CommentResponse,
    FeedServedResponse,
)
from podcast_mcp.gui.response_schemas_host import MediaUploadResponse
from podcast_mcp.gui.response_schemas_ops import FeaturesManifestResponse
from podcast_mcp.gui.response_schemas_record import (
    DocumentDeltaPayloadResponse,
    DocumentFileRevisionResponse,
    DocumentReviewResultResponse,
    DocumentSplitOutcomeResponse,
)
from podcast_mcp.gui.schemas import ProjectView, TrackView
from podcast_mcp.models.episode import ProxyProjectBasis, TimelineComment
from podcast_mcp.services.document import (
    CommentActionItemResult,
    CommentReplyResult,
    WaveformSnapWindow,
)
from podcast_mcp.services.media import WaveformStatusResult


class ProjectProjectionPatchResponse(BaseModel):
    """Partial ``ProjectView`` patch returned by ``?phase=`` slices other than ``full``/``shell``."""

    tracks: list[TrackView] | None = None
    comments: list[dict[str, Any]] | None = None
    clips: dict[str, Any] | None = None
    effects_by_track: dict[str, list[dict[str, Any]]] | None = None
    envelopes: list[dict[str, Any]] | None = None
    render_status: dict[str, Any] | None = None
    transcript: dict[str, Any] | None = None
    history: dict[str, Any] | None = None
    meta: dict[str, Any] | None = None


class GuestReviewMetaResponse(BaseModel):
    """Sanitized episode metadata exposed on guest review links."""

    name: str | None = None


class GuestReviewVersionResponse(BaseModel):
    """Sanitized review mix version metadata (excludes ``object_store_*`` fields)."""

    id: str
    label: str
    created_at: str
    audio_relpath: str
    duration_sec: float | None = None
    sha256: str | None = None
    source: str | None = None
    mp3_relpath: str | None = None


class GuestNewerVersionResponse(BaseModel):
    """Summary of the latest published review version when a pinned link is behind."""

    id: str
    label: str


class ReviewProjectViewResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/project``."""

    mode: Literal["review"]
    guest_mode: str
    reads_transcript_words: bool
    token: str
    author: str
    meta: GuestReviewMetaResponse
    timeline_duration_sec: float
    review_version: GuestReviewVersionResponse
    frozen_review_view: bool
    link_follows_latest: bool
    newer_version: GuestNewerVersionResponse | None = None
    comments: list[TimelineComment]
    tracks: list[TrackView]
    capabilities: list[str]


class ReviewPeaksResponse(RootModel[list[float]]):
    """Wire payload for ``GET /api/review/{token}/peaks`` (512 loudness values 0..1, or ``[]``)."""


class GuestProjectMetaResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/meta`` (omits host ``path``)."""

    mtime_ns: int
    size: int
    server_seq: int | None = None


class GuestAuditionSourceSpanResponse(BaseModel):
    """Mapped source interval for a track inside an audition window."""

    clock: Literal["source"]
    start: float
    end: float


class GuestAuditionEffectResponse(BaseModel):
    """Active (non-bypassed) processing chain effect on a track."""

    effect: str
    bypass: Literal[False]
    params: dict[str, Any]


class GuestAuditionProsodyResponse(BaseModel):
    """Guest-safe prosody summary (no host rerun hint or exception text)."""

    status: str
    segments: list[dict[str, Any]] | None = None
    truncated: bool | None = None
    error: str | None = None


class GuestAuditionTrackResponse(BaseModel):
    """Per-track caption and effect summary in ``GuestAuditionContextResponse``."""

    track_id: str
    kind: Literal["transcript_caption"]
    source_spans: list[GuestAuditionSourceSpanResponse]
    source_at_mid: float | None = None
    word_count: int
    text: str
    suppressed_only: bool
    effects: list[GuestAuditionEffectResponse]
    muted: bool
    word_aligner: str | None = None
    prosody: GuestAuditionProsodyResponse | None = None


class GuestAuditionSkewPairResponse(BaseModel):
    """Pairwise track source-clock delta and skew check."""

    track_a: str
    track_b: str
    source_delta_sec: float
    skew_sec: float
    skewed: bool


class GuestAuditionClipSkewResponse(BaseModel):
    """Cross-track clip skew summary in an audition window."""

    threshold_sec: float
    pairs: list[GuestAuditionSkewPairResponse]
    warnings: list[str]
    any_skewed: bool


class GuestAuditionCommentResponse(BaseModel):
    """Windowed comment summary in ``GuestAuditionContextResponse``."""

    id: str
    body: str
    author: str
    timeline_start: float
    timeline_end: float | None = None
    resolved: bool
    open_action_count: int


class GuestAuditionEditsResponse(BaseModel):
    """Pending and applied edits overlapping the audition window."""

    pending: list[dict[str, Any]]
    applied: list[dict[str, Any]]


class GuestAuditionStemStatusResponse(BaseModel):
    """Per-track stem existence and freshness in ``GuestAuditionRenderStatusResponse``."""

    stem_exists: bool | None = None
    stem_is_fresh: bool | None = None


class GuestAuditionRenderStatusResponse(BaseModel):
    """Render freshness summary inside ``GuestAuditionContextResponse``."""

    needs_rerender: bool | None = None
    tracks: dict[str, GuestAuditionStemStatusResponse]
    premix_exists: bool
    reconciliation_stale: bool


class GuestAuditionVisualResponse(BaseModel):
    """Per-track relative diagnostic PNG URLs (or generic error) when ``visual=True``."""

    track_id: str
    wave_path: str | None = None
    spec_path: str | None = None
    error: str | None = None


class GuestAuditionContextResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/audition-context``."""

    timeline_start: float
    timeline_end: float
    mid_sec: float
    detail: str
    tracks: list[GuestAuditionTrackResponse]
    clip_skew: GuestAuditionClipSkewResponse
    comments: list[GuestAuditionCommentResponse]
    edits: GuestAuditionEditsResponse
    render_status: GuestAuditionRenderStatusResponse
    warnings: list[str]
    summary: str
    prosody_notes: list[str]
    note: str
    visuals: list[GuestAuditionVisualResponse] | None = None


class GuestProxyDescriptorResponse(BaseModel):
    """Published proxy chunk descriptor and relative or signed chunk URLs."""

    hash: str
    chunk_sec: float
    overlap_ms: int
    chunk_count: int
    duration_sec: float
    urls: list[str]


class GuestProxyOccurrenceResponse(BaseModel):
    """Per-clip proxy artifact binding in ``GuestProxyManifestResponse``."""

    artifactId: str
    outputTrackId: str
    bakesMutes: bool


class GuestProxyCorsBlockedResponse(BaseModel):
    """CORS probe fallback notice when guests must fetch proxy chunks via the share."""

    status: str
    origin: str


class GuestProxyManifestResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/proxy/manifest``."""

    revision: str
    project_basis: ProxyProjectBasis
    tracks: dict[str, GuestProxyDescriptorResponse]
    artifacts: dict[str, GuestProxyDescriptorResponse]
    occurrences: dict[str, GuestProxyOccurrenceResponse]
    object_store_cors: GuestProxyCorsBlockedResponse | None = None


class GuestHistoryStateResponse(BaseModel):
    """Sanitized document history state for a guest viewer."""

    cursor: int | None = None
    head_id: str | None = None
    edit_head_id: str | None = None
    can_undo: bool
    can_redo: bool
    entries: list[dict[str, Any]] | None = None
    groups: list[dict[str, Any]] | None = None


class GuestDocumentStateResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/document/state`` and command ``snapshot``."""

    server_seq: int
    resync: bool | None = None
    state_token: str | None = None
    comments: list[TimelineComment] | None = None
    active_version_id: str | None = None
    history: GuestHistoryStateResponse | None = None
    file: DocumentFileRevisionResponse | None = None
    file_before: DocumentFileRevisionResponse | None = None
    project: ProjectView | None = None
    patch: ProjectProjectionPatchResponse | None = None
    delta: DocumentDeltaPayloadResponse | None = None


class GuestDocumentCommandRecordResponse(BaseModel):
    """Reduced command descriptor returned on guest document commands (type only)."""

    type: str


class GuestDocumentCommandResponse(BaseModel):
    """Wire payload for ``POST /api/review/{token}/daw/document/command``."""

    ok: Literal[True]
    type: Literal["Applied"]
    plane: Literal["document"] | None = None
    command: GuestDocumentCommandRecordResponse
    snapshot: GuestDocumentStateResponse | None = None
    server_seq: int
    idempotent: bool | None = None
    dry_run: bool | None = None
    history_head_id: str | None = None
    needs_confirmation: dict[str, Any] | None = None
    restore_conflicts: list[dict[str, Any]] | None = None
    review_result: DocumentReviewResultResponse | None = None
    split_outcome: DocumentSplitOutcomeResponse | None = None
    guest_step: bool | None = None


__all__ = [
    "BoundaryContext",
    "CommentActionItemResult",
    "CommentReplyResult",
    "CommentResponse",
    "FeaturesManifestResponse",
    "FeedServedResponse",
    "GuestAuditionClipSkewResponse",
    "GuestAuditionCommentResponse",
    "GuestAuditionContextResponse",
    "GuestAuditionEditsResponse",
    "GuestAuditionEffectResponse",
    "GuestAuditionProsodyResponse",
    "GuestAuditionRenderStatusResponse",
    "GuestAuditionSkewPairResponse",
    "GuestAuditionSourceSpanResponse",
    "GuestAuditionStemStatusResponse",
    "GuestAuditionTrackResponse",
    "GuestAuditionVisualResponse",
    "GuestDocumentCommandRecordResponse",
    "GuestDocumentCommandResponse",
    "GuestDocumentStateResponse",
    "GuestHistoryStateResponse",
    "GuestNewerVersionResponse",
    "GuestProjectMetaResponse",
    "GuestProxyCorsBlockedResponse",
    "GuestProxyDescriptorResponse",
    "GuestProxyManifestResponse",
    "GuestProxyOccurrenceResponse",
    "GuestReviewMetaResponse",
    "GuestReviewVersionResponse",
    "MediaUploadResponse",
    "ProjectProjectionPatchResponse",
    "ProjectView",
    "ReviewPeaksResponse",
    "ReviewProjectViewResponse",
    "WaveformSnapWindow",
    "WaveformStatusResult",
]
