from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
)

from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.models.deliver_skip import DeliverSkipOutput
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.models.feed import PinAuthor
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.project.transcript_context import GLOSSARY_TEXT_MAX_CHARS, VOCABULARY_MAX_ENTRIES
from podcast_mcp.services.collaboration import DEFAULT_TRANSCRIPT_EXPORT_FORMATS, ReviewRole
from podcast_mcp.services.document import FeedEdit, ProgramView
from podcast_mcp.services.document_sync import (
    COMMENT_BODY_MAX,
    DocumentCommandBody,
    FeedFieldBaseline,
    TranscriptReplacementOptions,
    WordTimingTargetPayload,
)
from podcast_mcp.services.pipeline import ExportTarget
from podcast_mcp.util.plain_text import PlainTerm

# Discriminated union — source of truth in document_sync.payloads.
DocumentCommandRequest = DocumentCommandBody


class PipelineRunRequest(BaseModel):
    path: str
    from_step: str | None = None
    only_step: str | None = None
    skip_steps: list[str] | None = None
    enabled_steps: list[str] | None = None
    unattended: bool | None = None
    config: dict[str, Any] | None = None
    use_working_set: bool = True
    # Run-only: re-run ASR over existing transcripts (never persisted).
    force_transcribe: bool = False
    # Run-only: re-time stored transcripts with the forced aligner from their ASR cache
    # (Studio Re-time words); never persisted.
    retime_words: bool = False
    # Run-only: the user confirmed replacing hand-edited transcripts (Studio Re-transcribe /
    # Re-time words); honoured only with force_transcribe or retime_words, even in Batch mode.
    # Never persisted.
    overwrite_edited: bool = False


class PipelineRetryRequest(BaseModel):
    model_config = {"extra": "forbid"}

    path: str
    job_id: str


class PipelineConfigPutRequest(BaseModel):
    path: str
    config: dict[str, Any] | None = None
    enabled_steps: list[str] | None = None
    unattended: bool | None = None
    reset: bool = False


class PipelineAnalyzeRequest(BaseModel):
    path: str
    apply: bool = False


class PipelineCancelRequest(BaseModel):
    job_id: str | None = None


class RenderPreviewRequest(BaseModel):
    path: str


class TranscriptRefineWaiveRequest(BaseModel):
    path: str
    reason: str = Field(min_length=1)


class TranscriptRefineDoneRequest(BaseModel):
    path: str
    notes: str | None = None
    expected_fingerprint: str | None = None


class TranscriptRefineStatusView(BaseModel):
    """The transcript check as the Review stage reads it."""

    status: Literal["pending", "done", "waived"]
    clear: bool
    stale: bool
    mode: Literal["require", "waive_unattended", "off"]
    fingerprint: str
    source: str | None = None
    notes: str = ""
    updated_at: str | None = None
    hint: str | None = None
    low_confidence_words: int
    low_confidence_threshold: float


class TranscriptRefineStampView(TranscriptRefineStatusView):
    """The host's reply to marking the check done. Guests never get the History step."""

    history_head_id: str | None = None


class TranscriptVocabularyPutRequest(BaseModel):
    path: str
    terms: list[PlainTerm] = Field(max_length=VOCABULARY_MAX_ENTRIES)
    guest_names: list[PlainTerm] = Field(max_length=VOCABULARY_MAX_ENTRIES)
    base_revision: str | None


class TranscriptGlossaryTextRequest(BaseModel):
    model_config = {"extra": "forbid"}
    path: str
    heard: str = Field(max_length=GLOSSARY_TEXT_MAX_CHARS)
    corrected: str = Field(max_length=GLOSSARY_TEXT_MAX_CHARS)


class BootstrapRunRequest(BaseModel):
    """Studio model downloads for Whisper, RNNoise, the word aligner and the speaker model."""

    components: list[str] | None = None
    whisper_model: str | None = None
    force: bool = False


class BootstrapCancelRequest(BaseModel):
    job_id: str | None = None


class BounceRequestBody(BaseModel):
    model_config = {"extra": "forbid"}
    exact_range: ExactRangeTarget | None = None
    path: str
    track_ids: list[str] | None = None
    start_s: float | None = None
    end_s: float | None = None
    formats: list[str] | None = None


class SpeakerSplitRequest(BaseModel):
    """Studio's Split speakers: the count is the host's, never guessed (``SpeakerService``)."""

    model_config = {"extra": "forbid"}
    path: str
    track_id: str
    speaker_count: int = Field(ge=2, le=8)
    names: list[Annotated[str, Field(max_length=80)]] | None = Field(default=None, max_length=8)
    dry_run: bool = False
    # Each named speaker's known-voice spans in SOURCE seconds, as the CLI and MCP take them.
    enrollment: (
        dict[
            Annotated[str, Field(max_length=80)],
            Annotated[list[tuple[float, float]], Field(min_length=1, max_length=16)],
        ]
        | None
    ) = Field(default=None, max_length=8)

    @field_validator("enrollment")
    @classmethod
    def _spans_run_forward(
        cls, value: dict[str, list[tuple[float, float]]] | None
    ) -> dict[str, list[tuple[float, float]]] | None:
        for name, spans in (value or {}).items():
            for start, end in spans:
                if not (0 <= start < end < float("inf")):
                    raise ValueError(f"{name}: each span needs 0 <= start < end")
        return value


class SpeakerMoveLaneSpanRequest(BaseModel):
    """Move a timeline range from one speaker-split lane to a sibling (``SpeakerService``)."""

    model_config = {"extra": "forbid"}
    path: str
    from_lane: str
    to_lane: str
    timeline_start: float
    timeline_end: float


class DawExportRequest(BaseModel):
    model_config = {"extra": "forbid"}
    path: str
    format: DawFormat


class DawExportStarted(BaseModel):
    job_id: str
    job: dict[str, Any]


class ExportRange(BaseModel):
    """A timeline range in seconds. Whether it is finite and inside the timeline is the route's 400."""

    model_config = {"extra": "forbid"}
    start_s: float
    end_s: float
    # The Part's file stem; the default is "<Episode> - Part N". Both are only meaningful with a range.
    name: str | None = Field(None, max_length=1024)
    overwrite: bool = False


class ExportDeliverablesRequest(BaseModel):
    path: str
    formats: list[dict[str, Any]] | None = None
    target: ExportTarget | None = None
    # Export this range as a numbered Part instead of the whole episode (not with ``target``).
    range: ExportRange | None = None


class ExportMasterTarget(BaseModel):
    integrated_lufs: float = Field(allow_inf_nan=False)
    true_peak_db: float = Field(allow_inf_nan=False)
    lra: float = Field(allow_inf_nan=False)


class ExportQcLimits(BaseModel):
    lufs_tolerance_lu: float = Field(allow_inf_nan=False)
    true_peak_tolerance_db: float = Field(allow_inf_nan=False)


class ExportSettingsEvidence(BaseModel):
    version: Literal[1]
    basis: str
    target: ExportTarget | None
    master_target: ExportMasterTarget
    qc_limits: ExportQcLimits
    audio_formats: list[Literal["mp3", "m4a", "aac", "opus", "ogg", "flac", "wav", "other"]]


class ExportSettingsAvailable(BaseModel):
    status: Literal["available"]
    settings: ExportSettingsEvidence


class ExportSettingsUnavailable(BaseModel):
    status: Literal["unavailable"]
    code: Literal["export_settings_unavailable"]


class ExportRevealRequest(BaseModel):
    path: str
    id: str
    """A listed export file's id; the server looks it up and never reads a path from here."""


class FeedEditRequest(BaseModel):
    """One edit to the episode's podcast listing; the empty string unsets."""

    path: str
    edit: FeedEdit
    by: PinAuthor = "person"
    """Who the pin is stamped as. An undo sends the original author back."""
    expected: FeedFieldBaseline | None = None
    """What the listing showed when an episode value's edit began."""


class FeedWriteRequest(BaseModel):
    """Write the episode's feed file."""

    path: str


class GroundedCopyDecideRequest(BaseModel):
    """Accept or reject pending grounded show-note or approved-clip copy proposals."""

    path: str
    accept_ids: list[str] = Field(default_factory=list)
    reject_ids: list[str] = Field(default_factory=list)
    allow_ungrounded: bool = False


class GroundedCopyCheckRequest(BaseModel):
    """Re-check stored grounded show-note and clip-copy proposals against the transcript."""

    path: str
    ids: list[str] | None = None


class SegmentSaveRequest(BaseModel):
    """Save clips of an episode into the segment library as a copy."""

    path: str
    name: str
    kind: str | None = None
    clip_ids: list[str] | None = None
    time_range: str | None = None
    role: TrackRole | None = None


class SegmentImportCommit(BaseModel):
    """Add a checked, waiting ``.sharecutseg`` upload to the library."""

    token: str


class KitSaveEntry(BaseModel):
    """One segment of a kit being saved from Studio, as the sheet sends it."""

    model_config = {"extra": "forbid"}

    segment_id: str
    at: StrictStr | StrictFloat
    version: StrictInt | None = None
    note: str | None = None


class KitSaveRequest(BaseModel):
    """Save a kit: a name and its entries in the order they apply. A kit touches no episode."""

    model_config = {"extra": "forbid"}

    name: str
    entries: list[KitSaveEntry]
    expected_version: Annotated[StrictInt, Field(ge=1)] | None = None
    expected_content_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class KitImportCommit(BaseModel):
    """Add a checked, waiting ``.sharecutkit`` upload to the library (a newer kit becomes the next version)."""

    model_config = {"extra": "forbid"}

    token: str


class TranscriptExportRequest(BaseModel):
    path: str
    formats: list[str] = list(DEFAULT_TRANSCRIPT_EXPORT_FORMATS)
    dry_run: bool = False
    with_text: bool = False


class ViewerSessionSnapshot(BaseModel):
    """Partial DAW transport snapshot (compat POST → typed commands)."""

    playhead_sec: float | None = None
    is_playing: bool | None = None
    audition_mode: str | None = None
    region: dict[str, Any] | None = None
    source: str | None = None
    track_id: str | None = None
    query: str | None = None
    match_index: int | None = None
    selection: dict[str, Any] | None = None
    viewer_mute: dict[str, bool] | None = None
    solo_tracks: dict[str, bool] | None = None
    tier: str | None = None
    dry_run: bool | None = None
    wav: str | None = None
    compare_segments: list[dict[str, Any]] | None = None
    ack_command_id: str | None = None
    client_id: str | None = None
    label: str | None = None


class SessionCommandRequest(BaseModel):
    """Typed command submit - agent, viewer, and CLI use the same shape."""

    client_id: str
    client_seq: int
    role: str = "viewer"
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = None
    causation_id: str | None = None
    label: str | None = None


class TrackView(BaseModel):
    range_media_seal: str = ""
    timeline_empty: bool = False
    id: str
    label: str
    role: str
    speaker: str | None = None
    gain_db: float = 0.0
    balance_stale: bool | None = None
    balance_ungated: bool | None = None
    balance_measured_lufs: float | None = None
    fader_db: float = 0.0
    muted: bool = False
    duration_sec: float | None = None
    fx_count: int = 0
    stem_is_fresh: bool | None = None
    has_source_audio: bool = False
    transcribed: bool = False
    # Its words were said in another file: its audio was replaced, and not transcribed since.
    transcript_stale: bool = False
    media_path: str | None = None
    # Id of the speaker split this track is a lane of (editorial.speaker_splits), else null.
    speaker_split_id: str | None = None
    speaker_audio_sec: float | None = None
    # Whose room-tone bed the track holds: none, one recorded or assigned, or one the pipeline
    # cut from the track's own audio (the only kind Clear removes).
    room_tone_kind: Literal["none", "recorded", "extracted"] = "none"
    # Cleaning that is on, but whose file is gone, so the raw recording plays.
    missing_cleaned_files: list[Literal["debleed", "gate_fill"]] = Field(default_factory=list)


class ProjectView(BaseModel):
    project_path: str
    meta: dict[str, Any]
    timeline_duration_sec: float
    tracks: list[TrackView]
    clips: dict[str, Any]
    chapters: list[dict[str, Any]]
    pending_edits: list[dict[str, Any]]
    # Pending staged record sessions (insert/replace); host payload only, never a share guest's.
    session_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    edit_boundaries: list[dict[str, Any]] = Field(default_factory=list)
    applied_edits: dict[str, Any]
    effects_by_track: dict[str, list[dict[str, Any]]]
    envelopes: list[dict[str, Any]]
    social_clips: list[dict[str, Any]] = Field(default_factory=list)
    comments: list[dict[str, Any]] = Field(default_factory=list)
    render_status: dict[str, Any]
    edit_impact: dict[str, Any]
    history: dict[str, Any]
    transcript: dict[str, Any] | None = None
    deliver_skip: list[DeliverSkipOutput] = Field(default_factory=list)
    deliver_empty: dict[DeliverSkipOutput, bool] = Field(default_factory=dict)
    video: ProgramView | None = Field(
        default=None,
        description="The camera Program. Host only: never sent to a share guest, null with no cameras.",
    )


class CommentCreateRequest(BaseModel):
    path: str
    body: str = Field(max_length=COMMENT_BODY_MAX)
    author: str
    timeline_start: float
    timeline_end: float | None = None
    track_ids: list[str] = Field(default_factory=list)
    action_texts: list[str] = Field(default_factory=list)
    edit_decision_id: str | None = None


class CommentPatchRequest(BaseModel):
    path: str
    body: str | None = Field(default=None, max_length=COMMENT_BODY_MAX)
    resolved: bool | None = None
    by: str | None = None
    track_ids: list[str] | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None


class CommentActionDoneRequest(BaseModel):
    path: str
    done: bool = True
    by: str


class CommentReplyRequest(BaseModel):
    path: str
    body: str = Field(max_length=COMMENT_BODY_MAX)
    author: str


class ShareCreateRequest(BaseModel):
    path: str
    role: ReviewRole = ReviewRole.COMMENTER
    with_mcp: bool = False
    mcp_profile: str | None = None
    review_version_id: str | None = None
    freeze: bool = False
    listen: bool = False


class ListenUpdateRequest(BaseModel):
    path: str
    restorable: bool = True


class ListenUndoRequest(BaseModel):
    path: str


class ShareRevokeRequest(BaseModel):
    path: str
    restorable: bool = False


class ShareRestoreRequest(BaseModel):
    path: str


class SharePauseRequest(BaseModel):
    path: str
    paused: bool = True


class ShareRevokeResponse(BaseModel):
    revoked: bool
    token: str
    restorable_until: str | None = None
    restore_ms: int | None = None


class ShareRestoreResponse(BaseModel):
    restored: bool
    token: str


class RoomRevokeResponse(BaseModel):
    session_id: str
    revoked: list[str]
    restorable_until: str | None = None
    restore_ms: int | None = None
    not_restorable: int = 0


class RoomRestoreResponse(BaseModel):
    session_id: str
    restored: list[str]


class RecordRoomCreateRequest(BaseModel):
    path: str
    expires_at: str | None = None
    target: dict[str, Any] | None = None
    land_first: bool = False
    with_video: bool = False


class RecordRoomRevokeRequest(BaseModel):
    path: str
    restorable: bool = False


class RecordRoomRestoreRequest(BaseModel):
    path: str


class RecordInviteReplaceRequest(BaseModel):
    path: str


class DelegatedSharingApprovalCreateRequest(BaseModel):
    path: str
    action: Literal[
        "create_review_share",
        "pause_review_share",
        "revoke_share",
        "restore_share",
        "create_record_room",
        "replace_record_invite",
        "revoke_record_room",
        "launch_network_viewer",
    ]
    scope_key: str
    actor_slug: str | None = None
    expires_at: str | None = None


class DelegatedSharingApprovalRevokeRequest(BaseModel):
    path: str


class NetworkViewerLaunchRequest(BaseModel):
    path: str
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    open_browser: bool = False
    tls: bool = False


class ShareDeliverRequest(BaseModel):
    path: str
    role: ReviewRole = ReviewRole.EDITOR
    public_base_url: str | None = None
    lan_host: str | None = None
    lan_port: int = Field(default=8765, ge=1, le=65535)
    tls: bool = True
    with_mcp: bool = False
    mcp_profile: str | None = None
    review_version_id: str | None = None
    pin: bool = False
    existing_token: str | None = None


class RecordInviteDeliverRequest(BaseModel):
    path: str
    role: Literal["guest", "producer"] = "guest"
    public_base_url: str | None = None
    lan_host: str | None = None
    lan_port: int = Field(default=8765, ge=1, le=65535)
    tls: bool = True
    reuse_existing: bool = True
    create_if_missing: bool = True
    with_video: bool = False
    expires_at: str | None = None


class TranscriptReplacementPreviewRequest(TranscriptReplacementOptions):
    path: str


class ExpectedTimingWord(BaseModel):
    text: str
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)


class TranscriptWordTimingContextRequest(BaseModel):
    path: str
    target: WordTimingTargetPayload
    expected_word: ExpectedTimingWord
