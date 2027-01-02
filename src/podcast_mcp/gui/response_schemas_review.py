"""Pydantic response schemas for Studio project projections and guest review share routes (#3123)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, GetJsonSchemaHandler, RootModel, model_serializer
from pydantic.json_schema import JsonSchemaValue

if TYPE_CHECKING:
    from pydantic_core import CoreSchema

from podcast_mcp.gui.response_schemas import (
    BoundaryContext,
    CommentResponse,
    FeedServedResponse,
    SpeakerMoveLaneSpanResponse,
)
from podcast_mcp.gui.response_schemas_host import (
    MediaUploadCancelResponse,
    MediaUploadResponse,
)
from podcast_mcp.gui.response_schemas_media import TranscriptPreviewTurnResponse
from podcast_mcp.gui.response_schemas_ops import FeaturesManifestResponse
from podcast_mcp.gui.response_schemas_record import (
    DocumentDeltaPayloadResponse,
    DocumentFileRevisionResponse,
    DocumentReviewResultResponse,
    DocumentSplitOutcomeResponse,
)
from podcast_mcp.models.editorial import TimelineComment
from podcast_mcp.models.proxy_basis import ProxyProjectBasis
from podcast_mcp.services.document import (
    CommentActionItemResult,
    CommentReplyResult,
    ExportedFileKind,
    HistoryPreviewResult,
    ProgramView,
    TranscriptReplacementPreview,
    WaveformSnapWindow,
    WordTimingContext,
)
from podcast_mcp.services.document_sync import ProjectView, TrackView
from podcast_mcp.services.jobs import GuestJob, GuestJobsStatus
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
    video: ProgramView | None = None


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


ApprovalStatus = Literal["none", "approved", "changed_since_approved"]


class LiveApprovalChangedBand(BaseModel):
    track_id: str
    track_label: str
    kind: Literal["audio", "level_fx", "timing"]
    source_id: str | None = None
    source: str | None = None
    source_intervals: list[list[float]] = Field(default_factory=list)
    summary: str


class GuestLiveApprovalResponse(BaseModel):
    status: ApprovalStatus
    can_approve: bool
    reviewer_role: str
    reviewer_label: str | None = None
    approved_edit_head_id: str | None = None
    approved_at: str | None = None
    current_edit_head_id: str
    pinned: bool = False
    version_id: str | None = None
    version_label: str | None = None
    changed_bands: list[LiveApprovalChangedBand] = Field(default_factory=list)


class GuestNewerVersionResponse(BaseModel):
    """Summary of the latest published review version when a pinned link is behind."""

    id: str
    label: str


class _DropNoneReviewModel(BaseModel):
    """Submodel base omitting ``None`` optional keys in JSON wire payloads."""

    @model_serializer(mode="wrap", when_used="json")
    def _omit_none(self, handler: Any) -> dict[str, Any]:
        return {k: v for k, v in handler(self).items() if v is not None}

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        _ = cls
        stripped = {k: v for k, v in core_schema.items() if k != "serialization"}
        return super().__get_pydantic_json_schema__(cast("CoreSchema", stripped), handler)


class GuestReviewPictureManifestEntryResponse(_DropNoneReviewModel):
    """One sanitized video proxy or full-resolution still entry.

    ``startSec`` and ``endSec`` are on the edited timeline. The file plays from
    ``mediaStartSec`` (0 when absent) at ``mediaRate`` (1 when absent); 0 holds that frame.
    """

    tier: Literal["proxy_360p", "proxy_540p", "full_res_still"]
    uri: str
    segmentIndex: int | None = None
    segmentHash: str | None = None
    bytes: int | None = None
    startSec: float | None = None
    endSec: float | None = None
    mediaStartSec: float | None = None
    mediaRate: float | None = None
    cameraId: str | None = None


class GuestReviewPictureTileResponse(_DropNoneReviewModel):
    """A camera on screen: the size of its picture, and its crop or all of it."""

    cameraId: str
    width: int
    height: int
    cx: float | None = None
    cy: float | None = None
    zoom: float | None = None
    whole: bool | None = None


class GuestReviewPictureFrameResponse(_DropNoneReviewModel):
    """The cameras on screen over a stretch of the show, the lead one first."""

    startSec: float
    endSec: float
    tiles: list[GuestReviewPictureTileResponse]


class GuestReviewPictureLayerResponse(_DropNoneReviewModel):
    """B-roll, a still or a name title over the cameras; ``look`` changes with its picture.

    The files that b-roll plays are the ``entries`` with its ``key`` as their camera. B-roll with
    ``seeThrough`` has none: the show under it is seen through its picture.
    """

    key: str
    kind: Literal["broll", "still", "lower_third"]
    startSec: float
    endSec: float
    row: int
    look: str
    name: str | None = None
    clip: GuestReviewPictureTileResponse | None = None
    seeThrough: bool | None = None


class GuestReviewPictureCaptionResponse(_DropNoneReviewModel):
    """The lines on screen from ``startSec`` until ``endSec``."""

    key: str
    startSec: float
    endSec: float
    lines: list[str]


class GuestReviewPictureManifestResponse(_DropNoneReviewModel):
    """Sanitized guest-safe proxy/still manifest.

    A version published before links showed grids has no ``frames``.
    """

    manifestVersion: str
    entries: list[GuestReviewPictureManifestEntryResponse]
    frames: list[GuestReviewPictureFrameResponse] | None = None
    layers: list[GuestReviewPictureLayerResponse] | None = None
    captions: list[GuestReviewPictureCaptionResponse] | None = None
    captionLook: str | None = None


class GuestReviewPictureSegmentResponse(_DropNoneReviewModel):
    """One 10 s picture segment descriptor."""

    index: int
    hash: str
    bytes: int
    startSec: float
    endSec: float


class GuestReviewPicturePinnedVersionResponse(_DropNoneReviewModel):
    """Pinned ``ReviewMixVersion`` integrity contract for frozen guest picture links."""

    versionId: str
    versionLabel: str | None = None
    manifestVersion: str
    expectedSegmentHashes: list[str]


class GuestReviewPictureVersionedManifestResponse(_DropNoneReviewModel):
    """Versioned segment list for ``frozenManifest`` or ``liveManifest``."""

    versionId: str | None = None
    manifestVersion: str
    segments: list[GuestReviewPictureSegmentResponse]


class GuestReviewPictureVersionedManifestsResponse(_DropNoneReviewModel):
    """Versioned segment manifests carried for frozen/live picture diffing."""

    frozenManifest: GuestReviewPictureVersionedManifestResponse | None = None
    liveManifest: GuestReviewPictureVersionedManifestResponse | None = None


class GuestReviewPictureEgressBudgetResponse(_DropNoneReviewModel):
    """Per-link review picture egress cap state."""

    capBytes: int
    consumedBytes: int
    nextSegmentBytes: int | None = None


class GuestReviewPictureResponse(_DropNoneReviewModel):
    """Sanitized Review-with-Picture payload for ``GET /api/review/{token}/project``."""

    enabled: bool = True
    deliver_listen: bool = False
    manifest: GuestReviewPictureManifestResponse
    pinnedVersion: GuestReviewPicturePinnedVersionResponse | None = None
    versionedManifests: GuestReviewPictureVersionedManifestsResponse | None = None
    cameraId: str | None = None
    aspectRatio: Literal["16:9", "9:16"] | None = None
    egressBudget: GuestReviewPictureEgressBudgetResponse | None = None
    egressExhausted: bool | None = None


class ReviewProjectViewResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/project``."""

    mode: Literal["review"]
    guest_mode: str
    reads_transcript_words: bool
    video_enabled: bool = False
    token: str
    author: str
    meta: GuestReviewMetaResponse
    timeline_duration_sec: float
    review_version: GuestReviewVersionResponse
    frozen_review_view: bool
    link_follows_latest: bool
    sharing_paused: bool = False
    paused_at: str | None = None
    newer_version: GuestNewerVersionResponse | None = None
    comments: list[TimelineComment]
    tracks: list[TrackView]
    capabilities: list[str]
    live_approval: GuestLiveApprovalResponse | None = None
    review_picture: GuestReviewPictureResponse | None = None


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
    chunk_hashes: list[str] | None = None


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


class HostProxyManifestResponse(BaseModel):
    """Wire payload for ``GET /api/proxy/manifest``: the share manifest's shape, read by the host.

    ``mode`` says which variant it lists. Edited chunk URLs point at
    ``GET /api/proxy/{track_id}/{hash}/{idx}`` on this server, Original ones (the raw
    recordings, with no chain, gate or restore) at ``GET /api/proxy/original/...``.
    """

    mode: Literal["edited", "original"]
    revision: str
    project_basis: ProxyProjectBasis
    tracks: dict[str, GuestProxyDescriptorResponse]
    artifacts: dict[str, GuestProxyDescriptorResponse]
    occurrences: dict[str, GuestProxyOccurrenceResponse]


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
    can_undo: bool | None = None
    needs_confirmation: dict[str, Any] | None = None
    restore_conflicts: list[dict[str, Any]] | None = None
    review_result: DocumentReviewResultResponse | None = None
    split_outcome: DocumentSplitOutcomeResponse | None = None
    guest_step: bool | None = None


class GuestJobEnvelopeResponse(BaseModel):
    """Wire payload for guest DAW job start, status, and cancel routes."""

    job: GuestJob


class GuestExportedFileRowResponse(BaseModel):
    """One listed exported file in ``GET /api/review/{token}/daw/export/files`` (omits ``ticket``)."""

    id: str
    name: str
    kind: ExportedFileKind
    label: str
    bytes: int
    current: bool
    downloadable: bool
    format: str | None = None


class GuestExportArchiveInfoResponse(BaseModel):
    """Downloadable zip summary in ``GET /api/review/{token}/daw/export/files`` (omits ``ticket``)."""

    name: str
    count: int
    bytes: int


class GuestExportFilesResponse(BaseModel):
    """Full listing payload for ``GET /api/review/{token}/daw/export/files``."""

    files: list[GuestExportedFileRowResponse]
    archive: GuestExportArchiveInfoResponse | None
    last_exported_at: str | None = None
    exporting: bool
    guest_render: bool
    revision: str | None = None


class GuestExportFilesRevisionResponse(BaseModel):
    """Unchanged-revision response for ``GET /api/review/{token}/daw/export/files?after=...``."""

    model_config = ConfigDict(extra="forbid")

    revision: str


class GuestTranscriptVocabularyResponse(BaseModel):
    """Wire payload for ``GET``/``PUT /api/review/{token}/daw/transcript/vocabulary``."""

    terms: list[str]
    guest_names: list[str]
    prompt_limit: int | None
    revision: str | None
    needs_retranscription: bool


class GuestTranscriptExportFileResponse(BaseModel):
    """One written file entry in ``POST /api/review/{token}/daw/transcript/export`` (omits ``path``)."""

    format: str
    name: str
    bytes: int
    language: str
    written: bool
    current: bool


class GuestTranscriptExportResponse(BaseModel):
    """Wire payload for ``POST /api/review/{token}/daw/transcript/export``."""

    language: str
    turns: int
    duration_sec: float
    preview: list[TranscriptPreviewTurnResponse]
    cue_sample: str | None
    files: list[GuestTranscriptExportFileResponse]
    text: str | None


class GuestEditImpactSegmentResponse(BaseModel):
    """One segment entry in ``GuestEditImpactResponse`` (path-bearing text becomes ``None``)."""

    id: str | None
    track_id: str | None
    start: float
    end: float
    duration_sec: float
    reason: str | None
    applied: bool
    review_required: bool


class GuestEditImpactResponse(BaseModel):
    """JSON report payload for ``GET /api/review/{token}/daw/edit-impact``."""

    total_removed_sec: float
    by_track_sec: dict[str, float]
    applied_count: int
    pending_review_count: int
    clip_count: int
    gap_count: int
    timeline_duration_sec: float
    segments: list[GuestEditImpactSegmentResponse]
    segments_total: int


class GuestEditImpactMarkdownResponse(BaseModel):
    """Markdown report payload for ``GET /api/review/{token}/daw/edit-impact?markdown=true``."""

    model_config = ConfigDict(extra="forbid")

    markdown: str


class GuestSocialClipCandidateResponse(BaseModel):
    """One social clip candidate in ``GET /api/review/{token}/daw/social-clips`` (omits ``exported_path``)."""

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


class GuestSocialClipsResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/social-clips``."""

    clips: list[GuestSocialClipCandidateResponse]
    total: int


class GuestDeliverOutputRowResponse(BaseModel):
    """One guest-visible output row in ``GET /api/review/{token}/daw/deliver/status``."""

    id: str
    title: str
    need: str
    state: str
    status: str
    skipped: bool = False
    holds_nothing: bool | None = None


class GuestDeliverStatusResponse(BaseModel):
    """Wire payload for ``GET /api/review/{token}/daw/deliver/status``."""

    rows: list[GuestDeliverOutputRowResponse]
    deliver_skip: list[str]
    next: str | None = None


class McpEndpointDiscoveryResponse(BaseModel):
    """Wire payload for ``GET /mcp/{token}``."""

    ok: Literal[True]
    token: str
    mcp_path: str
    mcp_alias_path: str
    transport: Literal["streamable-http-json"]
    note: str


__all__ = [
    "ApprovalStatus",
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
    "GuestDeliverOutputRowResponse",
    "GuestDeliverStatusResponse",
    "GuestDocumentCommandRecordResponse",
    "GuestDocumentCommandResponse",
    "GuestDocumentStateResponse",
    "GuestEditImpactMarkdownResponse",
    "GuestEditImpactResponse",
    "GuestEditImpactSegmentResponse",
    "GuestExportArchiveInfoResponse",
    "GuestExportFilesResponse",
    "GuestExportFilesRevisionResponse",
    "GuestExportedFileRowResponse",
    "GuestHistoryStateResponse",
    "GuestJob",
    "GuestJobEnvelopeResponse",
    "GuestJobsStatus",
    "GuestLiveApprovalResponse",
    "GuestNewerVersionResponse",
    "GuestProjectMetaResponse",
    "GuestProxyCorsBlockedResponse",
    "GuestProxyDescriptorResponse",
    "GuestProxyManifestResponse",
    "GuestProxyOccurrenceResponse",
    "GuestReviewMetaResponse",
    "GuestReviewPictureEgressBudgetResponse",
    "GuestReviewPictureManifestEntryResponse",
    "GuestReviewPictureManifestResponse",
    "GuestReviewPicturePinnedVersionResponse",
    "GuestReviewPictureResponse",
    "GuestReviewPictureSegmentResponse",
    "GuestReviewPictureVersionedManifestResponse",
    "GuestReviewPictureVersionedManifestsResponse",
    "GuestReviewVersionResponse",
    "GuestSocialClipCandidateResponse",
    "GuestSocialClipsResponse",
    "GuestTranscriptExportFileResponse",
    "GuestTranscriptExportResponse",
    "GuestTranscriptVocabularyResponse",
    "HostProxyManifestResponse",
    "LiveApprovalChangedBand",
    "McpEndpointDiscoveryResponse",
    "MediaUploadCancelResponse",
    "MediaUploadResponse",
    "ProjectProjectionPatchResponse",
    "ProjectView",
    "ReviewPeaksResponse",
    "ReviewProjectViewResponse",
    "SpeakerMoveLaneSpanResponse",
    "TranscriptPreviewTurnResponse",
    "TranscriptReplacementPreview",
    "WaveformSnapWindow",
    "WaveformStatusResult",
    "WordTimingContext",
]


class HistoryPreviewViewResponse(HistoryPreviewResult):
    view: ProjectView
