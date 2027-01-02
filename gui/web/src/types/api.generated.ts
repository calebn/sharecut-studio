/** Generated from FastAPI OpenAPI schema by scripts/export_api_types.py — do not edit by hand. Run `make schema-export`. */

export interface AgentAuditionResponse {
  seq: number;
  track_id: string | null;
  audition_mode: string;
}

/** Wire payload for ``POST /auth/agent-credential``. */
export interface AgentCredentialResponse {
  token: string;
  share_token: string;
  role: string;
  authorization: string;
  note: string;
}

export interface Art {
  src: string;
  alt: string;
}

export interface AudioFile {
  mime: string;
  bytes: number;
}

/** Wire payload for ``GET /auth/login``. */
export interface AuthLoginOptionsResponse {
  providers: AuthOAuthProvidersResponse;
  paths: AuthLoginPathsResponse;
}

/** Auth route paths advertised by ``GET /auth/login``. */
export interface AuthLoginPathsResponse {
  google: string;
  github: string;
  password: string;
  magic_link: string;
  passkey: string;
}

/** Wire payload for ``POST /auth/logout``. */
export interface AuthLogoutResponse {
  ok: true;
}

/** Wire payload for ``POST /auth/magic-link``. */
export interface AuthMagicLinkResponse {
  ok: true;
  email: string;
  dev_link: string | null;
}

/** Wire payload for ``GET /auth/me``. */
export interface AuthMeResponse {
  user: AuthUserResponse;
}

/** Configured OAuth provider availability map. */
export interface AuthOAuthProvidersResponse {
  google: boolean;
  github: boolean;
}

/** Wire payload for ``GET /auth/providers``. */
export interface AuthProvidersResponse {
  providers: AuthOAuthProvidersResponse;
  password: boolean;
  magic_link: boolean;
  passkeys: boolean;
  note: string;
}

/** Wire payload for password register/login and passkey login finish. */
export interface AuthSessionResponse {
  user: AuthUserResponse;
  session: string;
}

/** Sanitized share-identity user record. */
export interface AuthUserResponse {
  id: string;
  email: string;
  email_verified: boolean;
  display_name: string | null;
  has_password: boolean;
  google_sub: string | null;
  github_sub: string | null;
  created_at: string;
}

export interface AutoReframeResponse {
  camera_id: string;
  aspect: string;
  cx: number;
  cy: number;
  zoom: number;
  source: string;
  pixel_crop: PixelCropResponse;
  sampled_frames: number;
  face_frames: number;
  face_count_median: number;
  split_recommended: boolean;
  outlier_count: number;
  confidence: number;
}

export interface BleedRegion {
  kind: "late_gate" | "bleed_mute:off_speaker";
  actual_source: SourceSpan;
  source: SourceSpan;
  timeline: RangeInterval;
  restore_state: "available" | "saved" | "unavailable";
  target?: BleedRestoreTarget | null;
}

export interface BleedRestoreTarget {
  track_id: string;
  occurrence_kind: "explicit" | "implicit";
  clip: Clip;
  kind: "late_gate" | "bleed_mute:off_speaker";
  region: SourceSpan;
  mapping_revision?: "editorial-source-v1";
  media_seal: string;
  source_sha256: string;
  dependencies_digest: string;
  plan_digest: string;
  expected_head_id: string;
}

/** FFmpeg tool readiness in ``GET /api/bootstrap/status``. */
export interface BootstrapFfmpegToolResponse {
  state: string;
  source: string;
  hint?: string | null;
  version_problem?: BootstrapVersionProblemResponse | null;
}

/** Host capability flags reported by ``GET /api/bootstrap/status``. */
export interface BootstrapHostResponse {
  name: string;
  can_spawn_processes: boolean;
  loopback_is_trusted: boolean;
  media_tools: "executables" | "unavailable" | "in_process";
  transcription: "faster_whisper" | "whisper_cpp" | "unavailable";
  folder_picker: boolean;
  video: boolean;
}

/** Wire payload for ``POST /api/bootstrap/cancel``. */
export interface BootstrapJobResponse {
  job: SlotJobSnapshot | BootstrapJobSnapshot;
}

export interface BootstrapJobSnapshot {
  id: string;
  kind: "bootstrap";
  components: Array<string>;
  failed_components: Array<string>;
  whisper_model: string;
  status: string;
  current: number | null;
  total: number | null;
  message: string | null;
  error: string | null;
  download: Record<string, unknown> | null;
  failure: Record<string, unknown> | null;
  elapsed_sec: number;
  result: Record<string, unknown> | null;
}

/** Wire payload for ``GET /api/bootstrap/status-job``. */
export interface BootstrapJobStatusResponse {
  job?: SlotJobSnapshot | BootstrapJobSnapshot | null;
}

/** One model readiness record in bootstrap status and uninstall responses. */
export interface BootstrapModelStatusResponse {
  id: string;
  state: string;
  model?: string | null;
  label?: string | null;
  purpose?: string | null;
  tier?: "required" | "recommended" | null;
  size?: string | null;
  size_bytes?: number | null;
  path?: string | null;
  hint?: string | null;
  bootstrap?: string | null;
}

/** Wire payload for ``POST /api/bootstrap/run``. */
export interface BootstrapRunResponse {
  job: SlotJobSnapshot | BootstrapJobSnapshot;
  adopted: boolean;
}

/** Wire payload for ``GET /api/bootstrap/status``. */
export interface BootstrapStatusResponse {
  ready: boolean;
  cdn_base?: boolean | null;
  whisper_model?: string | null;
  whisper_models?: Array<BootstrapWhisperModelChoiceResponse> | null;
  host?: BootstrapHostResponse | null;
  tools: BootstrapToolsResponse;
  models: Array<BootstrapModelStatusResponse>;
}

/** Tool readiness map in ``GET /api/bootstrap/status``. */
export interface BootstrapToolsResponse {
  ffmpeg?: BootstrapFfmpegToolResponse | null;
}

/** Wire payload for ``DELETE /api/bootstrap/models/{model_id}``. */
export interface BootstrapUninstallModelResponse {
  ok: true;
  freed_bytes: number;
  model: BootstrapModelStatusResponse;
}

/** Parsed FFmpeg/FFprobe versions when mismatched or unsupported. */
export interface BootstrapVersionProblemFoundResponse {
  ffmpeg?: string | null;
  ffprobe?: string | null;
}

/** FFmpeg version mismatch or unsupported release details. */
export interface BootstrapVersionProblemResponse {
  kind: "unsupported" | "mismatch";
  found: BootstrapVersionProblemFoundResponse;
  needed: string;
}

/** One selectable Whisper model entry in ``GET /api/bootstrap/status``. */
export interface BootstrapWhisperModelChoiceResponse {
  id: string;
  label: string;
  size: string;
  description: string;
  cached?: boolean | null;
}

export interface BoundaryAudioWindow {
  url: string;
  window_start_sec: number;
  window_end_sec: number;
  duration_sec: number;
  seam_offset_sec: number;
}

export interface BoundaryAudition {
  token: string;
  actual_edit: TrimBoundaryEdit | RollBoundaryEdit;
  current: BoundaryAudioWindow;
  proposed: BoundaryAudioWindow;
}

export interface BoundaryContext {
  target: TrimBoundaryTarget | RollBoundaryTarget;
  token: string;
  track_id: string;
  geometry: Array<ClipGeometry>;
  current: BoundaryPosition;
  limits: BoundaryLimits;
}

export interface BoundaryLimits {
  min: number;
  max: number;
  fine_step_sec?: number;
  regular_step_sec?: number;
}

export interface BoundaryPosition {
  source_sec: number;
  timeline_sec: number;
}

export interface CallHealthResponse {
  noted?: boolean;
}

export interface CaptionCueResponse {
  start_sec: number;
  end_sec: number;
  lines: Array<string>;
  margin_v: number;
}

/** What captions an export of the program shows when; none while captions are off. */
export interface CaptionCuesResponse {
  cues: Array<CaptionCueResponse>;
}

/** The caption file in the export folder; ``output_relpath`` starts at the project folder. */
export interface CaptionFileResponse {
  fmt: "ass" | "srt" | "vtt";
  aspect: "16:9" | "9:16" | "1:1" | "4:5";
  output_relpath: string;
  cue_count: number;
}

export interface ChooseShow {
  kind?: "choose";
  shows: Array<ShowChoice>;
}

export interface Clip {
  id: string;
  track_id: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
  source_id?: string | null;
  fade_in_ms?: number;
  fade_out_ms?: number;
  fade_in_curve?: FadeCurve;
  fade_out_curve?: FadeCurve;
  gain_db?: number;
  join_in_mode?: ClipJoinMode;
  mute_regions?: Array<ClipMuteRegion>;
  auto_reduction?: boolean;
  bleed_restore?: ClipBleedRestore | null;
  timing?: ClipTiming | null;
  segment_ref?: SegmentRef | null;
}

export interface ClipBleedInspection {
  clip_id: string;
  track_id: string;
  auto_reduction?: boolean;
  plan_state: "disabled" | "ready" | "unavailable_evidence";
  artifact_state: "missing" | "stale" | "current";
  restore_state: "none" | "current" | "changed_content" | "unverified";
  reasons: Array<string>;
  fade_sec: number | null;
  reduction: "mute" | "attenuate" | null;
  attenuation_db: number | null;
  saved_source_regions: Array<SourceSpan>;
  regions: Array<BleedRegion>;
}

/** Occurrence-owned automatic attenuation choices bound to exact recording bytes. */
export interface ClipBleedRestore {
  source_sha256: string;
  regions: Array<SourceSpan>;
}

export interface ClipCopyProposal {
  id: string;
  clip_id: string;
  title: string;
  post: string;
  start_sec: number;
  end_sec: number;
  clock: string;
  status?: "pending" | "accepted" | "rejected";
  grounding_issues?: Array<GroundingIssue>;
  grounded?: boolean;
  created_at: string;
  decided_at?: string | null;
  author?: string;
}

export interface ClipGeometry {
  id: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
  source_id: string | null;
}

/** How an incoming clip meets the previous clip at render time. */
export type ClipJoinMode = "fade" | "crossfade" | "cut";

/** Source-media span muted inside a clip (mute-in-place). Render fades the clip out over the span's first ``fade_out_ms`` and back in over its last ``fade_in_ms`` (an approved tighten mute widens the span by the padded cut's fades, so the cut itself is silent). ``fill`` is the room tone laid under it (``tighten.filler_pad_mode: room_tone``), digital silence when None. A clip cut through the region keeps it whole, so the span may run past the clip's source edges and the clip stays silent up to its cut edge. */
export interface ClipMuteRegion {
  start_s: number;
  end_s: number;
  fill?: RoomToneFill | null;
  fade_out_ms?: number;
  fade_in_ms?: number;
  gain_db?: number | null;
}

export interface ClipTiming {
  kind?: "step";
  steps: Array<TimingStep>;
  method?: string;
  evidence?: string | null;
  drift_ppm?: number;
}

/** JSON-serializable representation of a persisted ``CommandAudit`` stamp. */
export interface CommandAuditWire {
  actor_kind: string | null;
  actor_author: string | null;
  outcome: "applied" | "unchanged" | "held" | null;
  file_before: Record<string, number> | null;
  file_after: Record<string, number> | null;
}

export interface CommandFix {
  kind?: "command";
  command:
    | "export_episode"
    | "create_show"
    | "link_show"
    | "choose_art"
    | "write_feed";
  args?: Record<string, string> | null;
}

export interface CommentActionItem {
  id: string;
  text: string;
  done?: boolean;
  completed_at?: string | null;
  completed_by?: string | null;
}

export interface CommentActionItemResult {
  comment_id: string;
  action_item: CommentActionItem;
}

export interface CommentDeletedResult {
  deleted: boolean;
  id: string;
}

/** Flat reply under a timeline comment (v1; no nested parent_reply_id). */
export interface CommentReply {
  id: string;
  body: string;
  author: string;
  created_at: string;
}

export interface CommentReplyResult {
  comment_id: string;
  reply: CommentReply;
  time_mentions?: Array<CommentTimeMention>;
}

/** Wire payload for ``POST /api/comments`` and ``PATCH /api/comments/{comment_id}``. */
export interface CommentResponse {
  comment: TimelineComment;
}

/** Source-recording interval anchoring a review comment across timeline edits (#3127). */
export interface CommentSourceAnchor {
  track_id: string;
  source_id?: string | null;
  source_start: number;
  source_end?: number | null;
}

/** Source-anchored live timestamp mention inside a comment or reply body (#3127). */
export interface CommentTimeMention {
  char_start: number;
  char_end: number;
  original_text: string;
  reply_id?: string | null;
  timeline_sec: number;
  audio_removed?: boolean;
  source_anchors?: Array<CommentSourceAnchor>;
}

export interface Credit {
  name: string;
  role: string;
  group?: string | null;
  img?: string | null;
  href?: string | null;
}

/** How much a half-copied recording has, and how long it says it is. */
export interface CutOff {
  sec: number;
  whole_sec: number;
}

/** Wire payload for ``GET /api/project/damaged-file``. */
export interface DamagedFileResponse {
  restorable_at: string | null;
}

/** Unreadable kit row in ``GET /api/kits``. */
export interface DamagedKitRowResponse {
  id: string;
  damaged: true;
  version: number;
  usable: false;
  problem: string;
  code: string;
}

/** Unreadable segment row in ``GET /api/segments``. */
export interface DamagedSegmentRowResponse {
  id: string;
  damaged: true;
  version: number;
  problem: string;
  code: string;
}

/** Wire payload for ``GET /api/export/daw/formats``. */
export interface DawExportFormatsResponse {
  rpp: string | null;
  aaf: string | null;
  sesx: string | null;
}

export interface DawExportStarted {
  job_id: string;
  job: Record<string, unknown>;
}

/** Wire payload for ``GET /api/shares/activity``. */
export interface DelegatedSharingActivityResponse {
  activity: Array<DelegatedSharingActivityRowResponse>;
}

/** Wire payload for one delegated-sharing Activity entry. */
export interface DelegatedSharingActivityRowResponse {
  activity_id: number;
  occurred_at: string;
  action: string;
  surface: string;
  actor_kind: string;
  actor_author?: string | null;
  outcome: string;
  scope_key: string;
  grant_id?: string | null;
  details: Record<string, string | number | boolean | null>;
}

/** Wire payload for ``POST /api/shares/approvals`` and revoke. */
export interface DelegatedSharingApprovalResponse {
  approval: DelegatedSharingGrantResponse;
}

/** Wire payload for ``GET /api/shares/approvals``. */
export interface DelegatedSharingApprovalsResponse {
  approvals: Array<DelegatedSharingGrantResponse>;
}

/** Wire payload for one scoped delegated-sharing host approval. */
export interface DelegatedSharingGrantResponse {
  grant_id: string;
  action: string;
  scope_key: string;
  actor_slug?: string | null;
  granted_by: string;
  granted_at: string;
  expires_at?: string | null;
  revoked_at?: string | null;
  revoked_by?: string | null;
  causation_id?: string | null;
  active: boolean;
}

/** One output row in ``GET /api/deliver/status``. */
export interface DeliverOutputRowResponse {
  id: string;
  title: string;
  need: string;
  state: string;
  status: string;
  skipped?: boolean;
  holds_nothing?: boolean | null;
}

/** Wire payload for ``GET /api/deliver/status``. */
export interface DeliverStatusResponse {
  rows: Array<DeliverOutputRowResponse>;
  deliver_skip: Array<string>;
  next?: string | null;
}

export interface Derived {
  kind?: "derived";
  rule: string;
}

/** Wire payload for ``POST /api/diagnostics/bundle``. */
export interface DiagnosticsBundleResponse {
  files: Array<string>;
  app_version: string;
  created_at: string;
  path: string;
  filename: string;
  support_url: string;
  size_bytes: number;
}

/** Wire payload for ``GET /api/diagnostics``. */
export interface DiagnosticsMetaResponse {
  report_available: boolean;
  pending_reports_count: number;
  support_url: string;
  privacy_url: string;
  repository_url: string;
  release_manifest_url: string | null;
}

/** Wire payload for ``DELETE /api/diagnostics/outbox/{entry_id}``. */
export interface DiagnosticsOutboxDeleteResponse {
  deleted: true;
  id: string;
}

/** Sanitized diagnostics outbox entry payload. */
export interface DiagnosticsOutboxEntryResponse {
  id: string;
  state:
    | "saved"
    | "sending"
    | "received"
    | "published"
    | "uncertain"
    | "needs_attention"
    | "expired"
    | "cancelled";
  queued_at: string;
  expires_at: string;
  updated_at: string;
  app_version: string;
  bundle_size_bytes: number;
  attempts: number;
  has_local_payload: boolean;
  cancelled_in_flight: boolean;
  can_retry: boolean;
  can_cancel: boolean;
  can_discard_local: boolean;
  can_delete: boolean;
  last_error_code: string | null;
  support_reference: string | null;
  status_url: string | null;
  report_status: string | null;
  issue_url: string | null;
  accepted_at: string | null;
  receipt_expires_at: string | null;
}

/** Wire payload for ``GET /api/diagnostics/outbox``. */
export interface DiagnosticsOutboxListResponse {
  entries: Array<DiagnosticsOutboxEntryResponse>;
  pending_count: number;
}

/** Wire payload for ``GET /api/diagnostics/report-status``. */
export interface DiagnosticsReportStatusResponse {
  status: string;
  issue_url: string | null;
  support_reference: string | null;
}

/** Wire payload for ``POST /api/diagnostics/submit``. */
export interface DiagnosticsSubmitResponse {
  status: string;
  status_url: string;
  support_reference: string | null;
  issue_url: string | null;
}

/** Journaled or dry-run command record in ``POST /api/document/command``. */
export interface DocumentCommandRecordResponse {
  server_seq: number;
  command_id: string;
  client_id: string;
  client_seq?: number | null;
  role: string;
  type: string;
  payload: Record<string, unknown>;
  causation_id?: string | null;
  ts_ns?: number | null;
  audit?: CommandAuditWire | null;
}

/** Wire payload for ``POST /api/document/command``. */
export interface DocumentCommandResponse {
  ok: true;
  type: "Applied";
  plane?: "document" | null;
  command: DocumentCommandRecordResponse;
  snapshot?:
    | DocumentResyncSnapshotResponse
    | DocumentDeltaSnapshotBodyResponse
    | DocumentFullSnapshotBodyResponse
    | DocumentPatchSnapshotBodyResponse
    | DocumentCommentsSnapshotBodyResponse
    | null;
  server_seq: number;
  idempotent?: boolean | null;
  dry_run?: boolean | null;
  history_head_id?: string | null;
  needs_confirmation?: Record<string, unknown> | null;
  restore_conflicts?: Array<Record<string, unknown>> | null;
  review_result?: DocumentReviewResultResponse | null;
  split_outcome?: DocumentSplitOutcomeResponse | null;
  guest_step?: boolean | null;
  outcome?: "held" | null;
  proposal_ids?: Array<string> | null;
  invalidated_run?: Record<string, unknown> | null;
}

/** Wire payload for ``GET /api/document/comments`` when materialized. */
export interface DocumentCommentsSnapshotBodyResponse {
  server_seq: number;
  comments: Array<Record<string, unknown>>;
  active_version_id: string | null;
  history: DocumentHistoryWireResponse;
  file?: DocumentFileRevisionResponse | null;
  file_before?: DocumentFileRevisionResponse | null;
  state_token: string;
}

/** Projection delta operations between two document sequence numbers. */
export interface DocumentDeltaPayloadResponse {
  base_seq: number;
  base_token: string;
  audience: string;
  projection: string;
  operations: Array<Record<string, unknown>>;
}

/** Delta document snapshot returned in ``POST /api/document/command``. */
export interface DocumentDeltaSnapshotBodyResponse {
  server_seq: number;
  file?: DocumentFileRevisionResponse | null;
  file_before?: DocumentFileRevisionResponse | null;
  active_version_id?: string | null;
  state_token?: string | null;
  delta: DocumentDeltaPayloadResponse;
}

/** Project file stamp inside document sync snapshots. */
export interface DocumentFileRevisionResponse {
  mtime_ns: number;
  size: number;
}

/** Full/shell document state snapshot. */
export interface DocumentFullSnapshotBodyResponse {
  server_seq: number;
  comments: Array<Record<string, unknown>>;
  active_version_id: string | null;
  history: DocumentHistoryWireResponse;
  file?: DocumentFileRevisionResponse | null;
  file_before?: DocumentFileRevisionResponse | null;
  project: ProjectView;
  state_token: string;
}

/** History summary inside document sync snapshots. */
export interface DocumentHistoryWireResponse {
  cursor: number;
  head_id: string;
  edit_head_id: string;
  can_undo: boolean;
  can_redo: boolean;
  groups: Array<Record<string, unknown>>;
  entries?: Array<Record<string, unknown>> | null;
  snapshots?: Array<Record<string, unknown>> | null;
}

/** Projected patch document state snapshot (e.g., ``detail``). */
export interface DocumentPatchSnapshotBodyResponse {
  server_seq: number;
  comments: Array<Record<string, unknown>>;
  active_version_id: string | null;
  history: DocumentHistoryWireResponse;
  file?: DocumentFileRevisionResponse | null;
  file_before?: DocumentFileRevisionResponse | null;
  patch: Record<string, unknown>;
  state_token: string;
}

/** Resync marker when a snapshot could not be materialized atomically. */
export interface DocumentResyncSnapshotResponse {
  server_seq: number;
  resync: true;
}

/** One held edit reported in ``ApproveEdits`` / ``RejectEdits`` replies. */
export interface DocumentReviewHeldResponse {
  id: string;
  label: string;
  reason: string;
  code?: string | null;
}

/** Summary of edits approved or rejected by a document command. */
export interface DocumentReviewResultResponse {
  count: number;
  held: Array<DocumentReviewHeldResponse>;
  approved_ids?: Array<string> | null;
  dropped_chapter_titles?: Array<string> | null;
}

/** Outcome summary attached to ``SplitAtTime`` replies. */
export interface DocumentSplitOutcomeResponse {
  kind: "split" | "suggested";
  times: Array<number>;
  pieces?: Array<DocumentSplitPieceResponse> | null;
}

/** One new right-hand clip created by ``SplitAtTime``. */
export interface DocumentSplitPieceResponse {
  track_id: string;
  clip_id: string;
}

export interface EditFix {
  kind?: "edit";
  edit: SetEdit | UnsetEdit;
}

/** What a trim, delete, cut or paste does to the time after it. ``ripple`` closes or opens time on every dialogue track (and the edited track), so speakers stay in sync. ``gap`` leaves silence or overwrites in place and moves nothing else. */
export type EditMode = "ripple" | "gap";

export interface EmptyHistoryDiffResult {
  diff: Record<string, unknown>;
  summary: Array<string>;
  from_index: null;
  to_index: null;
}

/** Downloadable zip summary in ``GET /api/export/files``. */
export interface ExportArchiveInfoResponse {
  name: string;
  count: number;
  bytes: number;
  ticket: string;
}

/** Wire payload for ``GET /api/export/deliverables/status``. */
export interface ExportDeliverablesStatusResponse {
  exporting: boolean;
  marker_only_exporting: boolean;
  currency:
    | "running"
    | "none"
    | "unrecorded"
    | "edited"
    | "needs_redoing"
    | "current";
  export_id?: string | null;
  finished_at?: string | null;
  edit_head_id?: string | null;
  applied_settings?: ExportSettingsEvidence | null;
  configured_settings?: ExportSettingsEvidence | null;
  configured_unavailable_code?: "export_settings_unavailable" | null;
  master_qc?: ExportMasterQcStatusResponse | null;
}

/** Wire payload for ``POST /api/export/files/reveal``. */
export interface ExportFileRevealResponse {
  revealed: boolean;
}

/** Wire payload for ``POST /api/export/files/save-copy``. */
export interface ExportFileSaveCopyResponse {
  saved: boolean;
}

/** Wire payload for ``GET /api/export/files``. */
export interface ExportFilesListResponse {
  files: Array<ExportedFileRowResponse>;
  archive: ExportArchiveInfoResponse | null;
  last_exported_at?: string | null;
  folder?: string | null;
}

/** Wire payload for the routes that start an export: bounce, deliverables and video renders. */
export interface ExportJobStartedResponse {
  job_id: string;
  job: SlotJobSnapshot | BootstrapJobSnapshot;
}

/** Peak and loudness QC summary for ``GET /api/export/deliverables/status``. */
export interface ExportMasterQcStatusResponse {
  target_integrated_lufs?: number | null;
  target_true_peak_db?: number | null;
  qc_true_peak_tolerance_db: number;
  measured_integrated_lufs?: number | null;
  measured_true_peak_db?: number | null;
  too_loud?: boolean;
  loudness_changed_lufs?: number | null;
}

export interface ExportMasterTarget {
  integrated_lufs: number;
  true_peak_db: number;
  lra: number;
}

export interface ExportPresetCatalogueResponse {
  deliver: Array<ExportPresetResponse>;
  bounce: Array<ExportPresetResponse>;
}

/** One ordinary audio format offered by the server, not a configured recipe. */
export interface ExportPresetResponse {
  key: "wav" | "mp3" | "flac" | "m4a";
  spec: Record<string, unknown>;
  encoder: string;
  muxer: string;
  label: string;
  guidance: string;
  available: boolean;
  unavailable_reason: string | null;
}

export interface ExportQcLimits {
  lufs_tolerance_lu: number;
  true_peak_tolerance_db: number;
}

export interface ExportSettingsAvailable {
  status: "available";
  settings: ExportSettingsEvidence;
}

export interface ExportSettingsEvidence {
  version: 1;
  basis: string;
  target: ExportTarget | null;
  master_target: ExportMasterTarget;
  qc_limits: ExportQcLimits;
  audio_formats: Array<
    "mp3" | "m4a" | "aac" | "opus" | "ogg" | "flac" | "wav" | "other"
  >;
}

export interface ExportSettingsUnavailable {
  status: "unavailable";
  code: "export_settings_unavailable";
}

export type ExportTarget = "broadcast" | "podcast" | "streaming";

/** One listed exported file in ``GET /api/export/files``. */
export interface ExportedFileRowResponse {
  id: string;
  name: string;
  kind:
    | "audio"
    | "transcript"
    | "chapters"
    | "feed"
    | "bounce"
    | "part"
    | "daw"
    | "video";
  label: string;
  bytes: number;
  current: boolean;
  format?: string | null;
  exported_at?: string | null;
  ticket: string;
}

export interface Fact_Art_ {
  value: Art | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_AudioFile_ {
  value: AudioFile | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_Union_str__int__float__bool__list_str___ {
  value: string | number | boolean | Array<string> | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_list_Credit__ {
  value: Array<Credit> | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_list_FeedChapter__ {
  value: Array<FeedChapter> | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_list_Soundbite__ {
  value: Array<Soundbite> | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

export interface Fact_list_Transcript__ {
  value: Array<Transcript> | null;
  source: Derived | Inherited | Measured | Minted | Pinned | Pending;
}

/** The shape of a clip edge's fade. Linear is the default and is left out of the file. */
export type FadeCurve = "linear" | "equal_power" | "s";

export type FailureKind =
  | "network"
  | "timeout"
  | "relay closed"
  | "rate limited"
  | "auth"
  | "unavailable"
  | "config"
  | "error";

/** Wire payload for ``GET /api/features``. */
export interface FeaturesManifestResponse {
  api_version: number;
  features: Array<string>;
}

export interface FeedChapter {
  at: number;
  title: string;
}

/** Wire payload for ``GET /api/feed``, ``POST /api/feed/edit``, and ``POST /api/feed/write``. */
export interface FeedServedResponse {
  view: FeedView;
  itemXml: string;
}

export interface FeedView {
  show: NoShow | ChooseShow | ReadyShow;
  channel: Record<string, Fact_Union_str__int__float__bool__list_str___>;
  item: Record<string, Fact_Union_str__int__float__bool__list_str___>;
  sections: Sections;
  notesHtml: string;
  driftDetail?: Record<string, string> | null;
  findings: Array<Finding>;
  file: "none" | "current" | "stale";
}

export interface FileProblem {
  name: string;
  state: string;
  code: string | null;
}

export interface FileTally {
  count: number;
  bytes: number;
}

export interface Finding {
  key: string | null;
  severity: "blocker" | "warn" | "info";
  platform: string | null;
  message: string;
  fix: EditFix | InputFix | CommandFix | null;
  chapterAt?: number | null;
}

/** Selected folder path from ``POST /api/project/pick-folder``. */
export interface FolderPickSelectedResponse {
  folder: string;
}

export interface FrameRateResponse {
  num: number;
  den: number;
  fps: number;
}

export interface GeneratingWaveformEntry {
  status?: "generating";
}

export interface GlossaryAddResponse {
  added: boolean;
  already: boolean;
  entry: GlossaryEntryResponse;
  message: string;
  history_head_id?: string | null;
}

export interface GlossaryEntryResponse {
  id: string;
  match: string;
  replace: string;
  match_type: "word" | "homophone";
  scope: "episode";
  added_at: string;
}

export interface GlossaryListEntryResponse {
  id: string;
  match: string;
  replace: string;
  match_type: "word" | "homophone";
  scope: "episode";
  added_at: string;
  active: boolean;
}

export interface GlossaryListResponse {
  scope: "episode";
  entries: Array<GlossaryListEntryResponse>;
  limit: number;
}

export interface GlossaryRemoveResponse {
  removed: boolean;
  entry: GlossaryEntryResponse | null;
  history_head_id?: string | null;
}

export interface GlossarySuggestionResponse {
  suggest: boolean;
  reason:
    | "unchanged"
    | "case_or_punctuation_only"
    | "no_letters"
    | "too_long"
    | "expands_itself"
    | "common_word"
    | "preserved"
    | "already"
    | "conflict"
    | "list_full"
    | null;
  already: boolean;
  entry: GlossaryEntryResponse | null;
  occurrences: number;
  scope: "episode";
}

/** One approved social clip summary returned by ``GET /api/feed/grounded-copy``. */
export interface GroundedCopyApprovedClipResponse {
  id: string;
  start_sec: number;
  end_sec: number;
  clock: string;
  title_suggestion?: string | null;
  speaker?: string | null;
}

/** Wire payload for ``POST /api/feed/grounded-copy/check``. */
export interface GroundedCopyCheckResponse {
  checked: GroundedCopyCheckSummaryResponse;
  groundedCopy: GroundedCopyListResponse;
}

/** Re-check summary nested in ``POST /api/feed/grounded-copy/check``. */
export interface GroundedCopyCheckSummaryResponse {
  show_notes: Array<ShowNoteBulletProposal>;
  clip_copy: Array<ClipCopyProposal>;
  ungrounded_count: number;
}

/** Wire payload for ``POST /api/feed/grounded-copy/decide``. */
export interface GroundedCopyDecideResponse {
  decision: GroundedCopyDecideSummaryResponse;
  groundedCopy: GroundedCopyListResponse;
  feed: FeedServedResponse;
}

/** Decision summary nested in ``POST /api/feed/grounded-copy/decide``. */
export interface GroundedCopyDecideSummaryResponse {
  accepted_ids: Array<string>;
  rejected_ids: Array<string>;
  notes_pinned: boolean;
  intro_pinned: boolean;
  feed_notes_html: string;
}

/** Wire payload for ``GET /api/feed/grounded-copy``. */
export interface GroundedCopyListResponse {
  show_notes: Array<ShowNoteBulletProposal>;
  clip_copy: Array<ClipCopyProposal>;
  link_callouts_detected: Array<LinkCalloutHit>;
  approved_clips: Array<GroundedCopyApprovedClipResponse>;
  notes_pinned: boolean;
  intro_pinned: boolean;
}

export interface GroundingIssue {
  kind:
    | "unsupported_name"
    | "unsupported_number"
    | "unsupported_claim"
    | "timestamp_out_of_range"
    | "missing_evidence";
  token: string;
  message: string;
}

/** Cross-track clip skew summary in an audition window. */
export interface GuestAuditionClipSkewResponse {
  threshold_sec: number;
  pairs: Array<GuestAuditionSkewPairResponse>;
  warnings: Array<string>;
  any_skewed: boolean;
}

/** Windowed comment summary in ``GuestAuditionContextResponse``. */
export interface GuestAuditionCommentResponse {
  id: string;
  body: string;
  author: string;
  timeline_start: number;
  timeline_end?: number | null;
  resolved: boolean;
  open_action_count: number;
}

/** Wire payload for ``GET /api/review/{token}/daw/audition-context``. */
export interface GuestAuditionContextResponse {
  timeline_start: number;
  timeline_end: number;
  mid_sec: number;
  detail: string;
  tracks: Array<GuestAuditionTrackResponse>;
  clip_skew: GuestAuditionClipSkewResponse;
  comments: Array<GuestAuditionCommentResponse>;
  edits: GuestAuditionEditsResponse;
  render_status: GuestAuditionRenderStatusResponse;
  warnings: Array<string>;
  summary: string;
  prosody_notes: Array<string>;
  note: string;
  visuals?: Array<GuestAuditionVisualResponse> | null;
}

/** Pending and applied edits overlapping the audition window. */
export interface GuestAuditionEditsResponse {
  pending: Array<Record<string, unknown>>;
  applied: Array<Record<string, unknown>>;
}

/** Active (non-bypassed) processing chain effect on a track. */
export interface GuestAuditionEffectResponse {
  effect: string;
  bypass: false;
  params: Record<string, unknown>;
}

/** Guest-safe prosody summary (no host rerun hint or exception text). */
export interface GuestAuditionProsodyResponse {
  status: string;
  segments?: Array<Record<string, unknown>> | null;
  truncated?: boolean | null;
  error?: string | null;
}

/** Render freshness summary inside ``GuestAuditionContextResponse``. */
export interface GuestAuditionRenderStatusResponse {
  needs_rerender?: boolean | null;
  tracks: Record<string, GuestAuditionStemStatusResponse>;
  premix_exists: boolean;
  reconciliation_stale: boolean;
}

/** Pairwise track source-clock delta and skew check. */
export interface GuestAuditionSkewPairResponse {
  track_a: string;
  track_b: string;
  source_delta_sec: number;
  skew_sec: number;
  skewed: boolean;
}

/** Mapped source interval for a track inside an audition window. */
export interface GuestAuditionSourceSpanResponse {
  clock: "source";
  start: number;
  end: number;
}

/** Per-track stem existence and freshness in ``GuestAuditionRenderStatusResponse``. */
export interface GuestAuditionStemStatusResponse {
  stem_exists?: boolean | null;
  stem_is_fresh?: boolean | null;
}

/** Per-track caption and effect summary in ``GuestAuditionContextResponse``. */
export interface GuestAuditionTrackResponse {
  track_id: string;
  kind: "transcript_caption";
  source_spans: Array<GuestAuditionSourceSpanResponse>;
  source_at_mid?: number | null;
  word_count: number;
  text: string;
  suppressed_only: boolean;
  effects: Array<GuestAuditionEffectResponse>;
  muted: boolean;
  word_aligner?: string | null;
  prosody?: GuestAuditionProsodyResponse | null;
}

/** Per-track relative diagnostic PNG URLs (or generic error) when ``visual=True``. */
export interface GuestAuditionVisualResponse {
  track_id: string;
  wave_path?: string | null;
  spec_path?: string | null;
  error?: string | null;
}

/** One guest-visible output row in ``GET /api/review/{token}/daw/deliver/status``. */
export interface GuestDeliverOutputRowResponse {
  id: string;
  title: string;
  need: string;
  state: string;
  status: string;
  skipped?: boolean;
  holds_nothing?: boolean | null;
}

/** Wire payload for ``GET /api/review/{token}/daw/deliver/status``. */
export interface GuestDeliverStatusResponse {
  rows: Array<GuestDeliverOutputRowResponse>;
  deliver_skip: Array<string>;
  next?: string | null;
}

/** Reduced command descriptor returned on guest document commands (type only). */
export interface GuestDocumentCommandRecordResponse {
  type: string;
}

/** Wire payload for ``POST /api/review/{token}/daw/document/command``. */
export interface GuestDocumentCommandResponse {
  ok: true;
  type: "Applied";
  plane?: "document" | null;
  command: GuestDocumentCommandRecordResponse;
  snapshot?: GuestDocumentStateResponse | null;
  server_seq: number;
  idempotent?: boolean | null;
  dry_run?: boolean | null;
  history_head_id?: string | null;
  needs_confirmation?: Record<string, unknown> | null;
  restore_conflicts?: Array<Record<string, unknown>> | null;
  review_result?: DocumentReviewResultResponse | null;
  split_outcome?: DocumentSplitOutcomeResponse | null;
  guest_step?: boolean | null;
}

/** Wire payload for ``GET /api/review/{token}/daw/document/state`` and command ``snapshot``. */
export interface GuestDocumentStateResponse {
  server_seq: number;
  resync?: boolean | null;
  state_token?: string | null;
  comments?: Array<TimelineComment> | null;
  active_version_id?: string | null;
  history?: GuestHistoryStateResponse | null;
  file?: DocumentFileRevisionResponse | null;
  file_before?: DocumentFileRevisionResponse | null;
  project?: ProjectView | null;
  patch?: ProjectProjectionPatchResponse | null;
  delta?: DocumentDeltaPayloadResponse | null;
}

/** Markdown report payload for ``GET /api/review/{token}/daw/edit-impact?markdown=true``. */
export interface GuestEditImpactMarkdownResponse {
  markdown: string;
}

/** JSON report payload for ``GET /api/review/{token}/daw/edit-impact``. */
export interface GuestEditImpactResponse {
  total_removed_sec: number;
  by_track_sec: Record<string, number>;
  applied_count: number;
  pending_review_count: number;
  clip_count: number;
  gap_count: number;
  timeline_duration_sec: number;
  segments: Array<GuestEditImpactSegmentResponse>;
  segments_total: number;
}

/** One segment entry in ``GuestEditImpactResponse`` (path-bearing text becomes ``None``). */
export interface GuestEditImpactSegmentResponse {
  id: string | null;
  track_id: string | null;
  start: number;
  end: number;
  duration_sec: number;
  reason: string | null;
  applied: boolean;
  review_required: boolean;
}

/** Downloadable zip summary in ``GET /api/review/{token}/daw/export/files`` (omits ``ticket``). */
export interface GuestExportArchiveInfoResponse {
  name: string;
  count: number;
  bytes: number;
}

/** Full listing payload for ``GET /api/review/{token}/daw/export/files``. */
export interface GuestExportFilesResponse {
  files: Array<GuestExportedFileRowResponse>;
  archive: GuestExportArchiveInfoResponse | null;
  last_exported_at?: string | null;
  exporting: boolean;
  guest_render: boolean;
  revision?: string | null;
}

/** Unchanged-revision response for ``GET /api/review/{token}/daw/export/files?after=...``. */
export interface GuestExportFilesRevisionResponse {
  revision: string;
}

/** One listed exported file in ``GET /api/review/{token}/daw/export/files`` (omits ``ticket``). */
export interface GuestExportedFileRowResponse {
  id: string;
  name: string;
  kind:
    | "audio"
    | "transcript"
    | "chapters"
    | "feed"
    | "bounce"
    | "part"
    | "daw"
    | "video";
  label: string;
  bytes: number;
  current: boolean;
  downloadable: boolean;
  format?: string | null;
}

/** Sanitized document history state for a guest viewer. */
export interface GuestHistoryStateResponse {
  cursor?: number | null;
  head_id?: string | null;
  edit_head_id?: string | null;
  can_undo: boolean;
  can_redo: boolean;
  entries?: Array<Record<string, unknown>> | null;
  groups?: Array<Record<string, unknown>> | null;
}

export interface GuestJob {
  id: string;
  status: string;
  current: number | null;
  total: number | null;
  message: string | null;
  error: string | null;
}

/** Wire payload for guest DAW job start, status, and cancel routes. */
export interface GuestJobEnvelopeResponse {
  job: GuestJob;
}

export interface GuestJobsStatus {
  running: boolean;
  job: GuestJob | null;
  jobs: Array<GuestJob>;
}

export interface GuestLiveApprovalResponse {
  status: "none" | "approved" | "changed_since_approved";
  can_approve: boolean;
  reviewer_role: string;
  reviewer_label?: string | null;
  approved_edit_head_id?: string | null;
  approved_at?: string | null;
  current_edit_head_id: string;
  pinned?: boolean;
  version_id?: string | null;
  version_label?: string | null;
  changed_bands?: Array<LiveApprovalChangedBand>;
}

/** Summary of the latest published review version when a pinned link is behind. */
export interface GuestNewerVersionResponse {
  id: string;
  label: string;
}

/** Wire payload for ``GET /api/review/{token}/daw/meta`` (omits host ``path``). */
export interface GuestProjectMetaResponse {
  mtime_ns: number;
  size: number;
  server_seq?: number | null;
}

/** CORS probe fallback notice when guests must fetch proxy chunks via the share. */
export interface GuestProxyCorsBlockedResponse {
  status: string;
  origin: string;
}

/** Published proxy chunk descriptor and relative or signed chunk URLs. */
export interface GuestProxyDescriptorResponse {
  hash: string;
  chunk_sec: number;
  overlap_ms: number;
  chunk_count: number;
  duration_sec: number;
  urls: Array<string>;
  chunk_hashes?: Array<string> | null;
}

/** Wire payload for ``GET /api/review/{token}/daw/proxy/manifest``. */
export interface GuestProxyManifestResponse {
  revision: string;
  project_basis: ProxyProjectBasis;
  tracks: Record<string, GuestProxyDescriptorResponse>;
  artifacts: Record<string, GuestProxyDescriptorResponse>;
  occurrences: Record<string, GuestProxyOccurrenceResponse>;
  object_store_cors?: GuestProxyCorsBlockedResponse | null;
}

/** Per-clip proxy artifact binding in ``GuestProxyManifestResponse``. */
export interface GuestProxyOccurrenceResponse {
  artifactId: string;
  outputTrackId: string;
  bakesMutes: boolean;
}

/** Sanitized episode metadata exposed on guest review links. */
export interface GuestReviewMetaResponse {
  name?: string | null;
}

/** The lines on screen from ``startSec`` until ``endSec``. */
export interface GuestReviewPictureCaptionResponse {
  key: string;
  startSec: number;
  endSec: number;
  lines: Array<string>;
}

/** Per-link review picture egress cap state. */
export interface GuestReviewPictureEgressBudgetResponse {
  capBytes: number;
  consumedBytes: number;
  nextSegmentBytes?: number | null;
}

/** The cameras on screen over a stretch of the show, the lead one first. */
export interface GuestReviewPictureFrameResponse {
  startSec: number;
  endSec: number;
  tiles: Array<GuestReviewPictureTileResponse>;
}

/** B-roll, a still or a name title over the cameras; ``look`` changes with its picture. The files that b-roll plays are the ``entries`` with its ``key`` as their camera. B-roll with ``seeThrough`` has none: the show under it is seen through its picture. */
export interface GuestReviewPictureLayerResponse {
  key: string;
  kind: "broll" | "still" | "lower_third";
  startSec: number;
  endSec: number;
  row: number;
  look: string;
  name?: string | null;
  clip?: GuestReviewPictureTileResponse | null;
  seeThrough?: boolean | null;
}

/** One sanitized video proxy or full-resolution still entry. ``startSec`` and ``endSec`` are on the edited timeline. The file plays from ``mediaStartSec`` (0 when absent) at ``mediaRate`` (1 when absent); 0 holds that frame. */
export interface GuestReviewPictureManifestEntryResponse {
  tier: "proxy_360p" | "proxy_540p" | "full_res_still";
  uri: string;
  segmentIndex?: number | null;
  segmentHash?: string | null;
  bytes?: number | null;
  startSec?: number | null;
  endSec?: number | null;
  mediaStartSec?: number | null;
  mediaRate?: number | null;
  cameraId?: string | null;
}

/** Sanitized guest-safe proxy/still manifest. A version published before links showed grids has no ``frames``. */
export interface GuestReviewPictureManifestResponse {
  manifestVersion: string;
  entries: Array<GuestReviewPictureManifestEntryResponse>;
  frames?: Array<GuestReviewPictureFrameResponse> | null;
  layers?: Array<GuestReviewPictureLayerResponse> | null;
  captions?: Array<GuestReviewPictureCaptionResponse> | null;
  captionLook?: string | null;
}

/** Pinned ``ReviewMixVersion`` integrity contract for frozen guest picture links. */
export interface GuestReviewPicturePinnedVersionResponse {
  versionId: string;
  versionLabel?: string | null;
  manifestVersion: string;
  expectedSegmentHashes: Array<string>;
}

/** Sanitized Review-with-Picture payload for ``GET /api/review/{token}/project``. */
export interface GuestReviewPictureResponse {
  enabled?: boolean;
  deliver_listen?: boolean;
  manifest: GuestReviewPictureManifestResponse;
  pinnedVersion?: GuestReviewPicturePinnedVersionResponse | null;
  versionedManifests?: GuestReviewPictureVersionedManifestsResponse | null;
  cameraId?: string | null;
  aspectRatio?: "16:9" | "9:16" | null;
  egressBudget?: GuestReviewPictureEgressBudgetResponse | null;
  egressExhausted?: boolean | null;
}

/** One 10 s picture segment descriptor. */
export interface GuestReviewPictureSegmentResponse {
  index: number;
  hash: string;
  bytes: number;
  startSec: number;
  endSec: number;
}

/** A camera on screen: the size of its picture, and its crop or all of it. */
export interface GuestReviewPictureTileResponse {
  cameraId: string;
  width: number;
  height: number;
  cx?: number | null;
  cy?: number | null;
  zoom?: number | null;
  whole?: boolean | null;
}

/** Versioned segment list for ``frozenManifest`` or ``liveManifest``. */
export interface GuestReviewPictureVersionedManifestResponse {
  versionId?: string | null;
  manifestVersion: string;
  segments: Array<GuestReviewPictureSegmentResponse>;
}

/** Versioned segment manifests carried for frozen/live picture diffing. */
export interface GuestReviewPictureVersionedManifestsResponse {
  frozenManifest?: GuestReviewPictureVersionedManifestResponse | null;
  liveManifest?: GuestReviewPictureVersionedManifestResponse | null;
}

/** Sanitized review mix version metadata (excludes ``object_store_*`` fields). */
export interface GuestReviewVersionResponse {
  id: string;
  label: string;
  created_at: string;
  audio_relpath: string;
  duration_sec?: number | null;
  sha256?: string | null;
  source?: string | null;
  mp3_relpath?: string | null;
}

/** One social clip candidate in ``GET /api/review/{token}/daw/social-clips`` (omits ``exported_path``). */
export interface GuestSocialClipCandidateResponse {
  id: string | null;
  track_id: string | null;
  start: number;
  end: number;
  score: number;
  reasons: Array<string | null>;
  title_suggestion: string | null;
  caption_suggestion: string | null;
  transcript_excerpt: string | null;
  speaker: string | null;
  review_required: boolean;
  approved: boolean;
  exported: boolean;
}

/** Wire payload for ``GET /api/review/{token}/daw/social-clips``. */
export interface GuestSocialClipsResponse {
  clips: Array<GuestSocialClipCandidateResponse>;
  total: number;
}

/** One written file entry in ``POST /api/review/{token}/daw/transcript/export`` (omits ``path``). */
export interface GuestTranscriptExportFileResponse {
  format: string;
  name: string;
  bytes: number;
  language: string;
  written: boolean;
  current: boolean;
}

/** Wire payload for ``POST /api/review/{token}/daw/transcript/export``. */
export interface GuestTranscriptExportResponse {
  language: string;
  turns: number;
  duration_sec: number;
  preview: Array<TranscriptPreviewTurnResponse>;
  cue_sample: string | null;
  files: Array<GuestTranscriptExportFileResponse>;
  text: string | null;
}

/** Wire payload for ``GET``/``PUT /api/review/{token}/daw/transcript/vocabulary``. */
export interface GuestTranscriptVocabularyResponse {
  terms: Array<string>;
  guest_names: Array<string>;
  prompt_limit: number | null;
  revision: string | null;
  needs_retranscription: boolean;
}

/** Wire payload for ``POST /api/handoff/cancel``. */
export interface HandoffCancelResponse {
  ok: true;
}

/** Wire payload for ``GET /api/handoff/page-token``. */
export interface HandoffPageTokenResponse {
  instance: string;
  session_token: string | null;
  bind_host: string;
}

/** Wire payload for ``GET /api/handoff/ping``. */
export interface HandoffPingResponse {
  instance: string;
  protocol: number;
  serves: boolean;
  mcp: boolean;
  version: string;
}

/** Wire payload for ``POST /api/handoff/record-invite-keys``. */
export interface HandoffRecordInviteKeysResponse {
  ok: boolean;
  host_fingerprint?: string | null;
  link_secret?: string | null;
  code?: string | null;
}

/** Wire payload for ``GET /api/health``. */
export interface HealthResponse {
  ok: true;
}

export interface HeldVideo {
  reason:
    | "disk_full"
    | "probe_tool_missing"
    | "store_unreachable"
    | "probe_unreadable"
    | "waiting_audio";
  sec: number;
}

export interface HistoryPreviewViewResponse {
  entry_id: string | null;
  snapshot_id: string | null;
  label: string;
  operation: string | null;
  params: Record<string, unknown>;
  created_at: string;
  summary: Array<string>;
  cleared_undone: number;
  comments_removed: number;
  recordings_removed: number;
  camera_places_kept: number;
  already_here: boolean;
  already_here_reason: string | null;
  view: ProjectView;
}

/** Wire payload for ``POST /api/shares/{share_token}/listen-undo``. */
export interface HostListenUndoResponse {
  restored: boolean;
  token: string;
  review_version_id: string;
  share: HostShareRowResponse;
}

/** Wire payload for ``POST /api/shares/{share_token}/listen-update``. */
export interface HostListenUpdateResponse {
  share: HostShareRowResponse;
  previous_version_id: string;
  review_version_id: string;
  restorable_until?: string | null;
  restore_ms?: number | null;
  changed: boolean;
}

export interface HostLiveApprovalResponse {
  status: "none" | "approved" | "changed_since_approved";
  current_edit_head_id: string;
  approved_count: number;
  changed_count: number;
  changed_bands?: Array<LiveApprovalChangedBand>;
  approvals: Array<LiveApprovalEntry>;
  cleared?: number | null;
}

export interface HostMcpActivityResponse {
  mounted: boolean;
  last_request_at: string | null;
  age_seconds: number | null;
}

/** Wire payload for ``GET /api/proxy/manifest``: the share manifest's shape, read by the host. ``mode`` says which variant it lists. Edited chunk URLs point at ``GET /api/proxy/{track_id}/{hash}/{idx}`` on this server, Original ones (the raw recordings, with no chain, gate or restore) at ``GET /api/proxy/original/...``. */
export interface HostProxyManifestResponse {
  mode: "edited" | "original";
  revision: string;
  project_basis: ProxyProjectBasis;
  tracks: Record<string, GuestProxyDescriptorResponse>;
  artifacts: Record<string, GuestProxyDescriptorResponse>;
  occurrences: Record<string, GuestProxyOccurrenceResponse>;
}

/** Minted live recording room payload. */
export interface HostRecordRoomPayload {
  session_id: string;
  guest: HostShareRowResponse;
  producer: HostShareRowResponse;
  unlanded_take: boolean;
  unlanded_takes: number;
  unlanded_saving: number;
  unlanded_stalled: number;
  land_first_possible: boolean;
  landed_first?: RecordLandResultSummary | null;
  left_behind?: number | null;
  left_behind_message?: string | null;
  warning?: string | null;
}

/** Wire payload for ``POST /api/shares/record``. */
export interface HostRecordRoomResponse {
  room: HostRecordRoomPayload;
}

/** Wire payload for ``POST /api/shares`` and ``POST /api/shares/record/{source_token}/replace``. */
export interface HostShareResponse {
  share: HostShareRowResponse;
}

/** One host-presented share link row (review or record). */
export interface HostShareRowResponse {
  id: string;
  token?: string | null;
  url?: string | null;
  kind: string;
  role?: string | null;
  record_role?: string | null;
  session_id?: string | null;
  guest_mode?: string | null;
  docs_role?: string | null;
  mcp_url?: string | null;
  mcp_profile?: string | null;
  usable: boolean;
  invite_closed?: boolean | null;
  revoked?: boolean;
  revoked_at?: string | null;
  restorable_until?: string | null;
  capabilities?: Array<string>;
  review_version_id?: string | null;
  review_version_label?: string | null;
  general_access?: string | null;
  require_sign_in?: boolean | null;
  follow_latest?: boolean | null;
  deliver_listen?: boolean | null;
  minted_by?: string | null;
  link_hidden?: string | null;
  paused?: boolean | null;
  paused_at?: string | null;
  tracked?: boolean;
  older?: boolean;
  created_at?: string | null;
  last_used_at?: string | null;
  expires_at?: string | null;
  warnings?: Array<HostShareWarningResponse> | null;
}

/** Non-blocking warning attached to a minted share link. */
export interface HostShareWarningResponse {
  code: string;
  message: string;
  origin?: string | null;
  rule?: Array<Record<string, unknown>> | null;
}

/** Wire payload for ``GET /api/shares``. */
export interface HostSharesListResponse {
  shares: Array<HostShareRowResponse>;
  public_origin: string;
}

/** How long the segment's file is now. */
export interface HostVideoGrownResponse {
  size: number;
}

export interface HostVideoOpenedResponse {
  segment_index: number;
}

/** How many segments of the host's own camera stand where (#6042). ``takes`` are those that have some of it. Nothing is recorded once less than ``reserve_bytes`` of ``free_bytes`` would be left. */
export interface HostVideoStatusResponse {
  waiting: number;
  on_timeline: number;
  failed: number;
  takes: Array<number>;
  free_bytes: number;
  reserve_bytes: number;
}

/** Single WebRTC ``RTCIceServer`` configuration entry. */
export interface IceServerResponse {
  urls: string | Array<string>;
  username?: string | null;
  credential?: string | null;
}

/** Wire payload for ``DELETE /api/import/inbox/{inbox_id}``. */
export interface ImportInboxDropResponse {
  dropped: string;
}

export interface InaudibleCutDetails {
  strategy: string;
  search_window_ms: number;
  max_shift_ms: number;
  trailing_energy_extended: boolean;
  absorb_trailing_silence: boolean;
}

export interface InaudibleCutPassthroughDetails {
  strategy: string;
}

export interface InaudibleCutPreview {
  track_id: string;
  timeline_mode: boolean;
  start: number;
  end: number;
  mode: "vocal_transcript_guided" | "waveform_only";
  shifted_start_ms: number;
  shifted_end_ms: number;
  confidence: number;
  details: InaudibleCutDetails | InaudibleCutPassthroughDetails;
}

export interface Inherited {
  kind?: "inherited";
  from: string;
}

/** Only a person can supply the value for ``key``; a surface asks, then sends a set. */
export interface InputFix {
  kind?: "input";
  key: string;
}

export interface InsertAnchorWire {
  kind: "clip" | "end";
  at_sec: number;
  track_id: string | null;
  source_id: string | null;
  source_sec: number | null;
  side: "before" | "after" | null;
  offset_s: number;
}

/** Outcome of saving or importing a show kit. */
export interface KitAddResultResponse {
  status: "added" | "unchanged" | "new_version" | "skipped";
  id: string;
  version: number;
}

/** One applied segment entry in ``POST /api/kits/apply``. */
export interface KitApplyEntryResponse {
  position: number;
  note?: string | null;
  dry_run: boolean;
  segment_id: string;
  segment_version: number;
  at: number;
  duration_sec: number;
  placement?: "ripple" | "own_lane" | null;
  operation: "insert_segment";
  affected_tracks: Array<string>;
  clip_count: number;
  timeline_duration_sec?: number | null;
  tracks: Record<string, string>;
  chapter_skipped?: string | null;
  chapter_added?: string | null;
  history_head_id?: string | null;
}

/** Wire payload for ``POST /api/kits/apply``. */
export interface KitApplyResponse {
  kit_id: string;
  kit_version: number;
  timeline_duration_before_sec: number;
  timeline_duration_after_sec: number;
  dry_run: boolean;
  entries: Array<KitApplyEntryResponse>;
  undo_steps?: number | null;
  plan_token?: string | null;
}

/** One segment of a kit: which one, which version, and where it goes. */
export interface KitEntry {
  segment_id: string;
  version?: number | null;
  at: number | "start" | "end";
  note?: string | null;
}

/** Wire payload for ``DELETE /api/kits/import/{staged_id}``. */
export interface KitImportCancelResponse {
  cancelled: string;
}

/** Wire payload for ``POST /api/kits/import``. */
export interface KitImportCommitResponse {
  kit: KitAddResultResponse;
  segments: Array<SegmentAddResultResponse>;
}

/** Per-outcome segment counts in ``POST /api/kits/import/preview``. */
export interface KitImportCountsResponse {
  added: number;
  new_version: number;
  unchanged: number;
}

/** One entry preview in ``POST /api/kits/import/preview``. */
export interface KitImportPreviewEntryResponse {
  position: number;
  segment_id: string;
  name: string;
  kind: string;
  duration_sec: number;
  at: number | "start" | "end";
  note?: string | null;
  outcome: "added" | "unchanged" | "new_version";
  version: number;
}

/** Wire payload for ``POST /api/kits/import/preview``. */
export interface KitImportPreviewResponse {
  token: string;
  name: string;
  kit_id: string;
  outcome: "added" | "unchanged" | "new_version" | "skipped";
  version: number;
  entry_count: number;
  counts: KitImportCountsResponse;
  entries: Array<KitImportPreviewEntryResponse>;
}

export interface KitOffer {
  offer: boolean;
  reason: string;
  kits: Array<OfferKit>;
  unusable: Array<UnusableKit>;
}

/** Healthy or unusable kit row in ``GET /api/kits``. */
export interface KitSummaryRowResponse {
  id: string;
  name: string;
  version: number;
  versions: Array<number>;
  entries: number;
  edit_entries: Array<KitEntry>;
  content_sha256: string;
  missing: number;
  usable: boolean;
  problem?: string | null;
}

export interface LanLaunchSummaryResponse {
  ok: boolean;
  url: string;
  host: string;
  port: number;
  already_running: boolean;
  tls: boolean;
  tls_fingerprint_sha256?: string | null;
  error?: string | null;
  hint?: string | null;
}

export interface LandConflictEntry {
  take_index: number;
  participant_id: string;
  segment_index: number;
  reason: string;
}

export interface LinkCalloutHit {
  at_sec: number;
  end_sec: number;
  clock: string;
  speaker: string;
  excerpt: string;
  matched_phrase: string;
}

export interface LiveApprovalChangedBand {
  track_id: string;
  track_label: string;
  kind: "audio" | "level_fx" | "timing";
  source_id?: string | null;
  source?: string | null;
  source_intervals?: Array<Array<number>>;
  summary: string;
}

export interface LiveApprovalEntry {
  share_id: string;
  reviewer_label: string;
  reviewer_role: string;
  status: "approved" | "changed_since_approved";
  approved_edit_head_id: string;
  approved_at: string;
  pinned?: boolean;
  version_id?: string | null;
  version_label?: string | null;
  changed_bands?: Array<LiveApprovalChangedBand>;
}

/** Wire payload for ``GET /mcp/{token}``. */
export interface McpEndpointDiscoveryResponse {
  ok: true;
  token: string;
  mcp_path: string;
  mcp_alias_path: string;
  transport: "streamable-http-json";
  note: string;
}

export interface Measured {
  kind?: "measured";
  file: string;
}

export interface MediaEntry {
  sha256: string;
  bytes: number;
}

/** Wire payload for ``DELETE /api/media/upload/{batch_id}`` and guest equivalent. */
export interface MediaUploadCancelResponse {
  cancelled: boolean;
  batch_id: string;
}

export interface Minted {
  kind?: "minted";
  at: string;
}

/** Wire payload for ``POST /api/shares/network-viewer`` (applied or held). */
export interface NetworkViewerLaunchResponse {
  ok?: boolean | null;
  url?: string | null;
  host?: string | null;
  port?: number | null;
  project_path?: string | null;
  already_running?: boolean | null;
  opened_browser?: boolean | null;
  pid?: number | null;
  static_built?: boolean | null;
  error?: string | null;
  hint?: string | null;
  tls?: boolean | null;
  tls_certfile?: string | null;
  tls_fingerprint_sha256?: string | null;
  network_url?: string | null;
  status?: string | null;
  proposal_ids?: Array<string> | null;
  summary?: string | null;
  message?: string | null;
  duplicate_of?: string | null;
}

export interface NoShow {
  kind?: "none";
  suggest: ShowSuggestion;
}

export interface OfferEntry {
  segment_id: string;
  version: number;
  at: "start" | "end" | number;
  note: string | null;
}

export interface OfferKit {
  id: string;
  name: string;
  version: number;
  entries: Array<OfferEntry>;
}

export interface OpenH264EligibilityPayload {
  target_os: string;
  target_arch: string;
  windows_edition?: string | null;
  eligible: boolean;
  recommended: boolean;
  reason: string;
  attribution_text: string;
  license_url: string;
  artifact_version?: string | null;
  artifact_soname?: string | null;
}

export interface OpenH264MutationResponse {
  status: OpenH264StatusResponse;
  action: string;
  downloaded_bytes: number;
}

export interface OpenH264StatePayload {
  status: string;
  user_acknowledged_cisco_notice: boolean;
  installed_version?: string | null;
  installed_soname?: string | null;
  library_sha256?: string | null;
  last_error?: string | null;
}

export interface OpenH264StatusResponse {
  eligibility: OpenH264EligibilityPayload;
  state: OpenH264StatePayload;
  view: OpenH264ViewPayload;
  video_ever_used: boolean;
  video_gate_enabled: boolean;
}

export interface OpenH264ViewPayload {
  visible: boolean;
  eligible: boolean;
  toggle_checked: boolean;
  toggle_enabled: boolean;
  requires_consent_ack: boolean;
  attribution_text: string;
  license_url: string;
  status_badge: string;
  detail_text: string;
  can_uninstall: boolean;
  encoder_profile: string;
  max_resolution: string;
}

/** One row of ``GET /api/project/other-versions``. */
export interface OtherVersionResponse {
  name: string;
  saved_at: string;
}

/** The file a b-roll plays: its previews are under ``quick_fp``, as a camera's are. */
export interface OverlayClipResponse {
  quick_fp: string;
  width: number;
  height: number;
  duration_sec: number;
}

/** How far a copy is. The total is 0 until the file is known. */
export interface OverlayCopyResponse {
  read_bytes: number;
  total_bytes: number;
}

export interface OverlayEntryResponse {
  id: string;
  kind: "broll" | "still" | "lower_third";
  start_sec: number;
  end_sec: number;
  duration_sec: number;
  ref: string;
  z: number;
  framing?: Record<string, OverlayFrameBoxResponse> | null;
  media_path?: string | null;
  name?: string | null;
  subtitle?: string | null;
  align?: "left" | "center" | "right";
  source_start?: number;
  sound?: boolean;
  sound_moved?: boolean;
  clip?: OverlayClipResponse | null;
}

/** What ``AddOverlay`` and ``UpdateOverlay`` take as ``ref`` and ``media_path``. */
export interface OverlayFileResponse {
  ref: string;
  media_path: string;
  kind: "broll" | "still";
  note?: string | null;
}

export interface OverlayFrameBoxResponse {
  aspect: "16:9" | "9:16" | "1:1";
  cx: number;
  cy: number;
  zoom: number;
  whole?: boolean;
}

export interface OverlayListResponse {
  visible?: boolean;
  overlays?: Array<OverlayEntryResponse>;
  total_count?: number;
  counts_by_kind?: Record<string, number>;
  aspect?: "16:9" | "9:16" | "1:1" | "4:5";
  width?: number;
  height?: number;
  overlays_digest?: string;
}

/** The chosen file, which nothing has copied yet. */
export interface OverlayPickSelectedResponse {
  path: string;
  kind: "broll" | "still";
  duration_sec: number | null;
  has_sound: boolean;
}

/** How ``track_id`` relates to ``peer_id``. */
export interface PairTopologyWire {
  track_id: string;
  peer_id: string;
  kind: "independent" | "bleed" | "contains_peer" | "duplicate" | "unknown";
  lag_ms: number | null;
  peer_level_db: number | null;
  tracking_frac: number;
  uncarried_frac: number;
  peer_voice_sec: number;
  preview?: TopologyPreviewWire;
}

/** WebAuthn authenticator selection criteria. */
export interface PasskeyAuthenticatorSelectionResponse {
  residentKey: string;
  userVerification: string;
}

/** WebAuthn credential descriptor. */
export interface PasskeyCredentialDescriptorResponse {
  type: string;
  id: string;
}

/** Wire payload for ``POST /auth/passkey/login/begin``. */
export interface PasskeyLoginBeginResponse {
  publicKey: PasskeyLoginPublicKeyResponse;
}

/** WebAuthn ``publicKey`` request options. */
export interface PasskeyLoginPublicKeyResponse {
  challenge: string;
  rpId: string;
  allowCredentials: Array<PasskeyCredentialDescriptorResponse>;
  userVerification: string;
  timeout: number;
}

/** WebAuthn public key credential parameter. */
export interface PasskeyPubKeyCredParamResponse {
  type: string;
  alg: number;
}

/** Wire payload for ``POST /auth/passkey/register/begin``. */
export interface PasskeyRegisterBeginResponse {
  publicKey: PasskeyRegisterPublicKeyResponse;
}

/** Wire payload for ``POST /auth/passkey/register/finish``. */
export interface PasskeyRegisterFinishResponse {
  ok: true;
  credential_id: string;
}

/** WebAuthn ``publicKey`` creation options. */
export interface PasskeyRegisterPublicKeyResponse {
  challenge: string;
  rp: PasskeyRelyingPartyResponse;
  user: PasskeyUserEntityResponse;
  pubKeyCredParams: Array<PasskeyPubKeyCredParamResponse>;
  excludeCredentials: Array<PasskeyCredentialDescriptorResponse>;
  authenticatorSelection: PasskeyAuthenticatorSelectionResponse;
  timeout: number;
}

/** WebAuthn Relying Party descriptor. */
export interface PasskeyRelyingPartyResponse {
  name: string;
  id: string;
}

/** WebAuthn user entity descriptor. */
export interface PasskeyUserEntityResponse {
  id: string;
  name: string;
  displayName: string;
}

export interface Pending {
  kind?: "pending";
  why: string;
  fix?: EditFix | InputFix | CommandFix | null;
}

export interface Pinned {
  kind?: "pinned";
  by: "person" | "agent" | "guest";
  drifted?: boolean;
}

/** Host component readiness map inside ``PipelineConfigResponse``. */
export interface PipelineComponentsResponse {
  ffmpeg: PipelineFfmpegComponentResponse;
  whisper: PipelineModelComponentResponse;
  rnnoise: PipelineModelComponentResponse;
  "word-aligner": PipelineModelComponentResponse;
}

/** Wire payload for ``GET /api/pipeline/config`` and ``PUT /api/pipeline/config``. */
export interface PipelineConfigResponse {
  defaults: Record<string, unknown>;
  config: Record<string, unknown>;
  enabled_steps: Array<string>;
  unattended: boolean;
  steps: Array<PipelineStepMetaResponse>;
  params: Array<PipelineParamFieldResponse>;
  components: PipelineComponentsResponse;
  forced_alignment: PipelineForcedAlignmentResponse;
  whisper_models: Array<BootstrapWhisperModelChoiceResponse>;
  step_names: Array<string>;
  export_presets: ExportPresetCatalogueResponse;
}

/** FFmpeg readiness block inside ``PipelineConfigResponse.components``. */
export interface PipelineFfmpegComponentResponse {
  state: "installed" | "missing";
  path?: string | null;
  source?: string | null;
  hint?: string | null;
}

/** Resolved forced-alignment availability inside ``PipelineConfigResponse``. */
export interface PipelineForcedAlignmentResponse {
  enabled: boolean;
  model: string | null;
  requested: boolean | null;
  installed: boolean;
  blocked: boolean;
  reason: string;
}

/** Wire payload for pipeline job start/retry/cancel endpoints. */
export interface PipelineJobResponse {
  job: SlotJobSnapshot | BootstrapJobSnapshot;
}

/** Model readiness block inside ``PipelineConfigResponse.components``. */
export interface PipelineModelComponentResponse {
  id?: string | null;
  state: string;
  model?: string | null;
  label?: string | null;
  purpose?: string | null;
  tier?: "required" | "recommended" | null;
  size?: string | null;
  size_bytes?: number | null;
  path?: string | null;
  hint?: string | null;
  bootstrap?: string | null;
}

/** One curated pipeline parameter field in ``PipelineConfigResponse.params``. */
export interface PipelineParamFieldResponse {
  path: string;
  label: string;
  description: string;
  type: "number" | "integer" | "boolean" | "string" | "enum" | "object";
  default: unknown;
  group: "common" | "advanced";
  section: string;
  affects: Array<string>;
  minimum?: number | null;
  maximum?: number | null;
  unit?: string | null;
  enum?: Array<string> | null;
}

/** Wire payload for ``POST /api/pipeline/setup-run``. */
export interface PipelineSetupRunResponse {
  queued: boolean;
}

/** Wire payload for ``GET /api/pipeline/status``. */
export interface PipelineStatusResponse {
  running: boolean;
  job: SlotJobSnapshot | BootstrapJobSnapshot | null;
  jobs: Array<SlotJobSnapshot | BootstrapJobSnapshot>;
  running_count: number;
  waiting_for_setup?: boolean | null;
}

/** One pipeline step definition in ``PipelineConfigResponse.steps``. */
export interface PipelineStepMetaResponse {
  id: string;
  index: number;
  group: string;
  title: string;
  summary: string;
  kind: "tooling" | "gate" | "heuristic";
  depends_on: Array<string>;
  requires_components: Array<string>;
  param_sections: Array<string>;
  enabled_by_default: boolean;
}

/** Wire payload for ``GET /api/pipeline/steps``. */
export interface PipelineStepsResponse {
  steps: Array<string>;
}

export interface PixelCropResponse {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PopulatedHistoryDiffResult {
  from_index: number;
  to_index: number;
  from_label: string;
  to_label: string;
  operation: string | null;
  params: Record<string, unknown> | null;
  diff: Record<string, unknown>;
  summary: Array<string>;
}

export interface PrecorrectReportAvailableResponse {
  command_id: string;
  report_id: string;
  report_version: 1;
  report_status: "available";
  applied: boolean;
  glossary_applied: number;
  cross_track_applied: number;
  speaker_ran: boolean;
  speaker_skipped_reason: string | null;
  report_path: string | null;
  report: Record<string, unknown>;
}

export interface PrecorrectReportUnavailableResponse {
  command_id: string;
  report_id: string;
  report_version: 1;
  report_status: "unavailable";
}

/** A span of the finding's track to listen to, on the timeline. */
export interface PreviewClipWire {
  voice: "both" | "peer" | "own";
  start: number;
  end: number;
}

export interface ProfileWarmCancelResult {
  status: "requested" | "inactive";
}

export interface ProfileWarmResult {
  status: "ready" | "unavailable" | "deferred" | "cancelled";
}

export interface ProgramCameraView {
  id: string;
  label: string;
  follows_track_id: string;
  wide: boolean;
  synced: boolean;
  media_ids: Array<string>;
  synced_media_ids: Array<string>;
  proposed_starts: Record<string, number>;
  framing: Array<ProgramFramingView>;
}

export interface ProgramCaptionsView {
  enabled: boolean;
  style_id: string | null;
  max_lines: number;
}

export interface ProgramColorsView {
  text: string;
  box: string;
  highlight: string;
}

export interface ProgramFramingView {
  aspect: "16:9" | "9:16" | "1:1";
  cx: number;
  cy: number;
  zoom: number;
  whole?: boolean;
}

export interface ProgramOutputView {
  aspect: "16:9" | "9:16" | "1:1";
  fps_num: number;
  fps_den: number;
}

/** What a timeline needs to draw an overlay; ``GET /api/video/overlays`` has the rest. */
export interface ProgramOverlayView {
  id: string;
  kind: "broll" | "still" | "lower_third";
  label: string;
  start: number;
  end: number;
  row: number;
  source_start: number;
}

export interface ProgramShotView {
  id: string;
  start: number;
  end: number;
  cam: string;
  also: Array<string>;
  layout: number;
  source: "auto" | "pinned";
  reviewed: boolean;
  reason: string | null;
  locked_by: "pin" | "reviewed" | "comment" | null;
  held_by_comment: string | null;
  framing: Array<ProgramFramingView>;
}

export interface ProgramView {
  mode: "auto" | "manual";
  director: Record<string, unknown>;
  switch_count: number;
  summary: string;
  cameras: Array<ProgramCameraView>;
  shots: Array<ProgramShotView>;
  overlays: Array<ProgramOverlayView>;
  unreviewed_ids: Array<string>;
  captions: ProgramCaptionsView;
  colors: ProgramColorsView;
  font: "inter" | "nunito" | "source_serif" | "bebas_neue";
  outputs: Array<ProgramOutputView>;
}

/** Wire payload for ``POST /api/project/close``. */
export interface ProjectCloseResponse {
  ok: true;
}

/** Wire payload for ``GET /api/project/meta``. */
export interface ProjectMetaResponse {
  path: string;
  mtime_ns: number;
  size: number;
  server_seq?: number | null;
}

/** Wire payload for ``POST /api/project/move``. */
export interface ProjectMoveResponse {
  project_path: string;
  previous_path: string;
}

/** Wire payload for ``POST /api/project/create``, ``POST /api/project/open``, and ``POST /api/projects/recent/duplicate``. */
export interface ProjectPathNameResponse {
  project_path: string;
  name: string;
}

/** Cancelled OS dialog outcome. */
export interface ProjectPickCancelledResponse {
  cancelled: true;
  detail?: string | null;
}

/** Selected project path from ``POST /api/project/pick``. */
export interface ProjectPickSelectedResponse {
  project_path: string;
}

/** Unavailable OS dialog outcome. */
export interface ProjectPickUnavailableResponse {
  unavailable: true;
  detail?: string | null;
}

/** Partial ``ProjectView`` patch returned by ``?phase=`` slices other than ``full``/``shell``. */
export interface ProjectProjectionPatchResponse {
  tracks?: Array<TrackView> | null;
  comments?: Array<Record<string, unknown>> | null;
  clips?: Record<string, unknown> | null;
  effects_by_track?: Record<string, Array<Record<string, unknown>>> | null;
  envelopes?: Array<Record<string, unknown>> | null;
  render_status?: Record<string, unknown> | null;
  transcript?: Record<string, unknown> | null;
  history?: Record<string, unknown> | null;
  meta?: Record<string, unknown> | null;
  video?: ProgramView | null;
}

/** Wire payload for ``POST /api/project/reveal`` and ``POST /api/projects/recent/reveal``. */
export interface ProjectRevealResponse {
  revealed: boolean;
}

export interface ProjectView {
  project_path: string;
  meta: Record<string, unknown>;
  timeline_duration_sec: number;
  tracks: Array<TrackView>;
  clips: Record<string, unknown>;
  chapters: Array<Record<string, unknown>>;
  pending_edits: Array<Record<string, unknown>>;
  session_suggestions?: Array<Record<string, unknown>>;
  edit_boundaries?: Array<Record<string, unknown>>;
  applied_edits: Record<string, unknown>;
  effects_by_track: Record<string, Array<Record<string, unknown>>>;
  envelopes: Array<Record<string, unknown>>;
  social_clips?: Array<Record<string, unknown>>;
  comments?: Array<Record<string, unknown>>;
  render_status: Record<string, unknown>;
  edit_impact: Record<string, unknown>;
  history: Record<string, unknown>;
  transcript?: Record<string, unknown> | null;
  deliver_skip?: Array<"chapters" | "listen" | "feed" | "clips">;
  deliver_empty?: Record<string, boolean>;
  /** The camera Program. Host only: never sent to a share guest, null with no cameras. */
  video?: ProgramView | null;
}

export interface ProsodyEnergyRangeWire {
  min: number;
  max: number;
}

export interface ProsodyOverlayBoundaryWire {
  timeline_sec: number;
  strength: number;
  kind: "word_gap" | "segment_end";
  pause_sec: number;
}

export interface ProsodyOverlayFreshTrack {
  track_id: string;
  status: "fresh";
  segments: Array<ProsodyOverlaySegmentWire>;
  boundaries: Array<ProsodyOverlayBoundaryWire>;
  prominent_words: Array<ProsodyOverlayWordWire>;
  energy_db: ProsodyEnergyRangeWire | null;
}

export interface ProsodyOverlayHintedTrack {
  track_id: string;
  status: "stale" | "missing" | "unavailable";
  hint: string;
  segments: Array<ProsodyOverlaySegmentWire>;
  boundaries: Array<ProsodyOverlayBoundaryWire>;
  prominent_words: Array<ProsodyOverlayWordWire>;
  energy_db: ProsodyEnergyRangeWire | null;
}

export interface ProsodyOverlayReport {
  schema: "prosody_overlay.v1";
  tracks: Array<ProsodyOverlayFreshTrack | ProsodyOverlayHintedTrack>;
}

export interface ProsodyOverlaySegmentWire {
  source_start: number;
  source_end: number;
  spans: Array<TimelineSpanWire>;
  energy_thirds: Array<ProsodyOverlayThirdWire>;
  trend: "falling" | "rising" | "flat";
  drop_db: number;
  line: string;
}

export interface ProsodyOverlayThirdWire {
  db: number;
  spans: Array<TimelineSpanWire>;
}

export interface ProsodyOverlayWordWire {
  text: string;
  score: number;
  word_index: number | null;
  timeline_sec: number | null;
}

export interface ProxyClipBasis {
  track_id: string;
  origin_track_id: string;
  source_id: string | null;
  source_start: number;
  source_end: number;
  timeline_start: number;
  timeline_end: number;
}

export interface ProxyProjectBasis {
  history_head_id: string;
  render_hashes: Record<string, string>;
  clips: Record<string, ProxyClipBasis>;
}

/** ``[start_s, end_s)`` in source seconds that the solver certified quiet. */
export interface QuietSpan {
  start_s: number;
  end_s: number;
}

export interface RangeInterval {
  start: number;
  end: number;
}

export interface ReadyShow {
  kind?: "ready";
  id: string;
}

export interface ReadyWaveformEntry {
  status?: "ready";
  key: string;
  sample_rate: number;
  channels: number;
  total_frames: number;
  base_spp: number;
  level_factor: number;
  bins_per_tile: number;
  levels: Array<WaveformLevel>;
}

export interface RecentCard {
  path: string;
  name: string;
  opened_at: string;
  duration_sec: number | null;
  edited_at: string | null;
  peaks: Array<number>;
  stage: string;
  chip: RecentChip;
  folder_missing: boolean;
}

export interface RecentChip {
  text: string;
  state: string;
}

/** Wire payload for ``DELETE /api/projects/recent``. */
export interface RecentProjectForgetResponse {
  removed: boolean;
}

/** Wire payload for ``GET /api/projects/recent``. */
export interface RecentProjectsResponse {
  projects: Array<RecentCard>;
}

/** Wire payload for ``POST /api/record/assign-track``. */
export interface RecordAssignTrackResponse {
  participant_id: string;
  display_name: string;
  role: string;
  status: "matched" | "new" | "ambiguous";
  track_id: string;
  track_label: string;
  reason: string;
  message: string;
  candidates: Array<RecordTrackCandidateResponse>;
  changed: boolean;
  note?: string | null;
}

/** Client capability flags exposed in record bootstrap. */
export interface RecordBootstrapBuildResponse {
  capture: boolean;
  monitor: boolean;
  upload: boolean;
}

/** Minimal episode metadata exposed in record bootstrap. */
export interface RecordBootstrapEpisodeResponse {
  name: string;
}

/** Live recording bootstrap payload for ``GET /api/rec/{token}/bootstrap``. */
export interface RecordBootstrapLiveResponse {
  mode: "record";
  kind: string;
  token: string | null;
  role: string | null;
  session_id: string | null;
  capabilities: Array<string>;
  episode: RecordBootstrapEpisodeResponse;
  room: RecordBootstrapRoomCapsResponse;
  build: RecordBootstrapBuildResponse;
  expires_at: string | null;
  video_enabled?: boolean;
  ice_servers?: Array<IceServerResponse>;
  ice_expires_in_ms?: number | null;
}

/** Recovery-only bootstrap payload for ``GET /api/rec/{token}/bootstrap``. */
export interface RecordBootstrapRecoveryResponse {
  mode: "record_recovery";
  kind: string;
  token: string | null;
  role: string;
  session_id: string;
  participant_id: string;
  participant_name: string;
  capabilities: Array<string>;
  episode: RecordBootstrapEpisodeResponse;
  build: RecordBootstrapBuildResponse;
  takes: Array<RecordRecoveryBootstrapTakeResponse>;
  uploads: RecordUploadStatusResponse;
  expires_at: string | null;
  inbox?: RecordRecoveryInboxResponse | null;
}

/** Room participant capacity limits. */
export interface RecordBootstrapRoomCapsResponse {
  recorded_cap: number;
  producer_cap: number;
  live_media: "mesh" | "sfu";
}

/** A stretch of one take during which a recorded participant had consented. */
export interface RecordConsentWindowResponse {
  start_wall_ms: number;
  end_wall_ms?: number | null;
}

/** Wire payload for ``POST /api/record/discard-take``. */
export interface RecordDiscardTakeResponse {
  session_id: string;
  clips: Array<Record<string, unknown>>;
  comments: Array<Record<string, unknown>>;
  staged: Array<Record<string, unknown>>;
  align_fallback: boolean;
  ingest_suggest: boolean;
  drift_ms?: number | null;
  drift: Array<Record<string, unknown>>;
  deferred_rollbacks_pending?: number | null;
  room_tone_asks?: Array<RoomToneAsk> | null;
  conflicts?: Array<LandConflictEntry> | null;
  discarded_take: number;
}

/** Append-at-end landing target. */
export interface RecordEndTargetResponse {
  kind: "end";
}

/** Confirmed no-audio index, never a file acknowledgement. */
export interface RecordExclusionResponse {
  excluded: true;
}

/** Wire payload for ``GET /api/record/ice-servers`` and ``GET /api/rec/{token}/ice-servers``. */
export interface RecordIceServersResponse {
  ice_servers: Array<IceServerResponse>;
  expires_in_ms?: number | null;
  has_turn?: boolean;
  live_media?: "mesh" | "sfu";
}

/** One recording that is in temporary storage and not on the episode. */
export interface RecordInboxItemResponse {
  envelope_id: string;
  state: "waiting" | "needs_attention";
  reason:
    | "queued"
    | "take_open"
    | "unchecked"
    | "first_take"
    | "room_tone_exists"
    | "refetch"
    | "disk_full"
    | "land_failed"
    | "landed_different"
    | "no_key"
    | "record_damaged"
    | "upload_refused"
    | "past_removal"
    | "unknown_session"
    | "recovered"
    | "unverified"
    | "unmatched"
    | "other";
  kind: "take" | "room_tone" | null;
  take_index: number | null;
  session_id: string | null;
  sent_at: string;
  delete_by: string;
  duration_ms: number;
}

/** Insert-at-time landing target. */
export interface RecordInsertTargetResponse {
  kind: "insert";
  at_sec: number;
}

/** Wire payload for ``POST /api/shares/deliver-record``. */
export interface RecordInviteDeliveryResponse {
  ok?: boolean | null;
  delivery_ready?: boolean | null;
  has_live_keys?: boolean | null;
  reused_existing_room?: boolean | null;
  session_id?: string | null;
  role?: string | null;
  url?: string | null;
  code?: string | null;
  delivery?: ShareDeliveryCheckResponse | null;
  relay_capacity?: RelayCapacityReportResponse | null;
  share?: HostShareRowResponse | null;
  qr_text?: string | null;
  qr_svg?: string | null;
  lan_launch?: LanLaunchSummaryResponse | null;
  error?: string | null;
  hint?: string | null;
  status?: string | null;
  proposal_ids?: Array<string> | null;
  summary?: string | null;
  message?: string | null;
  duplicate_of?: string | null;
}

/** Landing report included when ``land_first`` lands recordings before minting. */
export interface RecordLandResultSummary {
  session_id: string;
  clips: Array<Record<string, unknown>>;
  comments: Array<Record<string, unknown>>;
  staged: Array<Record<string, unknown>>;
  align_fallback: boolean;
  ingest_suggest: boolean;
  drift_ms?: number | null;
  drift: Array<Record<string, unknown>>;
  deferred_rollbacks_pending?: number | null;
  room_tone_asks?: Array<RoomToneAsk> | null;
  conflicts?: Array<LandConflictEntry> | null;
}

/** A live marker/comment dropped during one of the room's takes. */
export interface RecordLiveCommentResponse {
  id: string;
  take_index: number;
  recording_ms: number;
  pressed_wall_ms: number;
  created_ns?: number;
  author: string;
  body: string;
  landed?: boolean;
}

/** Participant state inside a host record room snapshot. */
export interface RecordParticipantStateResponse {
  participant_id: string;
  role: "host" | "guest" | "producer";
  display_name: string;
  connected?: boolean;
  consented?: boolean | null;
  consented_wall_ms?: number | null;
  muted?: boolean;
  headphones_ack?: boolean;
  storage_blocked?: boolean;
  recovery_pending?: boolean;
  joined_wall_ms: number;
  connected_wall_ms?: number | null;
  removed?: boolean;
  removed_wall_ms?: number | null;
  named_wall_ms?: number | null;
  display_label?: string | null;
  reconnecting_since_wall_ms?: number | null;
}

/** Pause/resume interval inside a recording take. */
export interface RecordPauseEntryResponse {
  seq: number;
  pause_wall_ms: number;
  resume_wall_ms?: number | null;
  pause_reason?: "host_reconnect" | null;
}

/** Announced Quiet-please pre-roll countdown. */
export interface RecordPreRollRoundResponse {
  round: number;
  requested_wall_ms: number;
  duration_ms: number;
  participant_ids: Array<string>;
}

/** Take metadata exposed to recovery guests on bootstrap. */
export interface RecordRecoveryBootstrapTakeResponse {
  take_index: number;
  recording_ms: number;
  stopped_wall_ms: number | null;
  session_start_wall_ms: number;
  pauses?: Array<RecordPauseEntryResponse>;
  excluded_segments?: Array<number>;
  owed_segments: number;
  consent_lead_ms: number | null;
  declined_spans?: Array<RecordRecoveryDeclinedSpanResponse>;
}

/** Recording-clock span of a take this recovery guest had declined. */
export interface RecordRecoveryDeclinedSpanResponse {
  start_ms: number;
  duration_ms: number;
}

/** Upload service a recovery page may use. */
export interface RecordRecoveryInboxResponse {
  broker_origin: string;
}

/** Minted or existing recovery link descriptor. */
export interface RecordRecoveryLinkPayloadResponse {
  id: string;
  token: string;
  url: string;
  kind: string;
  role: string;
  record_role: string;
  session_id: string;
  participant_id: string;
  capabilities: Array<string>;
  created_at: string;
  last_used_at: string;
  expires_at: string | null;
  revoked: boolean;
  usable: boolean;
  warnings?: Array<RecordRecoveryWarningResponse> | null;
}

/** Wire payload for ``POST /api/record/sessions/{session_id}/recovery-link``. */
export interface RecordRecoveryLinkResponse {
  recovery_link: RecordRecoveryLinkPayloadResponse;
}

/** Non-blocking warning attached to a minted recovery link. */
export interface RecordRecoveryWarningResponse {
  code: string;
  message: string;
}

/** Wire payload for ``POST /api/record/sessions/{session_id}/refuse-removed-audio``. */
export interface RecordRefuseRemovedAudioResponse {
  session_id: string;
  participant_id: string;
  refused: boolean;
}

/** A finished pause: where it falls on the recording clock, and how long it lasted. */
export interface RecordRemovedSendPauseResponse {
  at_ms: number;
  length_ms: number;
}

/** A removed guest's open send of what was recorded before the removal. */
export interface RecordRemovedSendResponse {
  expires_wall_ms: number;
  takes: Array<RecordRemovedSendTakeResponse>;
  discarded_takes: Array<number>;
}

/** How much of one take a removed guest may still send. */
export interface RecordRemovedSendTakeResponse {
  take_index: number;
  limit_ms: number;
  total_ms: number;
  cut_running: boolean;
  pauses: Array<RecordRemovedSendPauseResponse>;
  timing?: RemovedTakeTiming | null;
}

/** Replace-range landing target. */
export interface RecordReplaceTargetResponse {
  kind: "replace";
  from_sec: number;
  to_sec: number;
  track_ids: Array<string>;
}

/** Wire payload for ``DELETE /api/record/sessions/{session_id}/recovery-link/{participant_id}``. */
export interface RecordRevokedRecoveryLinksResponse {
  session_id: string;
  participant_id: string;
  revoked: Array<string>;
}

/** Active or completed room-tone countdown round. */
export interface RecordRoomToneRoundResponse {
  round: number;
  requested_wall_ms: number;
  duration_ms: number;
  participant_ids?: Array<string>;
}

/** Upload status for a participant's room-tone recording. */
export interface RecordRoomToneStatusResponse {
  take_index: number;
  participant_id: string;
  segment_index: number;
  acked_parts: Array<number>;
  file_ack: boolean;
  join_offset_ms: number;
  landed: boolean;
  land_failed: boolean;
  expected_parts?: number | null;
  file_sha256?: string | null;
  byte_length?: number | null;
  clipping_regions?: Array<Array<number>> | null;
  clipping_truncated?: boolean | null;
  land_conflict_reason?: string | null;
  kind: string;
}

/** Participant recovery and track summary in ``GET /api/record/sessions``. */
export interface RecordSessionParticipantResponse {
  participant_id: string;
  display_name: string;
  display_label?: string | null;
  role: string;
  track_id: string | null;
  recovery_status:
    | "incomplete"
    | "sending"
    | "received"
    | "needs_attention"
    | "not_recorded"
    | "undone";
  missing_takes: Array<number>;
  landed_takes: Array<number>;
  land_failed_takes: Array<number>;
  not_recorded_takes: Array<number>;
  undone_takes?: Array<number>;
  conflict_reason: string | null;
  held_takes?: Array<number>;
  recovery_link: RecoveryLinkSummary | null;
  room_tone?: RecordSessionRoomToneResponse | null;
  recorded_until?: Array<RecordedUntil>;
  video?: SessionVideo | null;
  inbox?: Array<RecordInboxItemResponse>;
  absent_takes?: Array<number>;
  partly_absent_takes?: Array<number>;
}

export interface RecordSessionRoomToneResponse {
  state: "held" | "sending" | "saved" | "failed" | "ask" | "kept";
  track_id: string | null;
}

/** One record session card in ``GET /api/record/sessions``. */
export interface RecordSessionSummaryResponse {
  session_id: string;
  number: number | null;
  planned_number: number;
  name: string | null;
  state: "open" | "ended";
  video_status: "off" | "ok" | "unreadable";
  target_kind: string | null;
  takes: Array<RecordSessionTakeSummaryResponse>;
  participants: Array<RecordSessionParticipantResponse>;
  removed_people?: Array<RemovedPerson>;
  landed: boolean;
  ended_at: string | null;
}

/** Take duration summary in ``GET /api/record/sessions``. */
export interface RecordSessionTakeSummaryResponse {
  take_index: number;
  recording_ms: number;
}

/** Wire payload for ``GET /api/record/sessions``. */
export interface RecordSessionsListResponse {
  sessions: Array<RecordSessionSummaryResponse>;
  inbox_other?: Array<RecordInboxItemResponse>;
  inbox_checked_at?: string | null;
}

/** Wire payload for ``POST /api/record/command``. */
export interface RecordSnapshotResponse {
  version: number;
  session_id: string;
  state: "lobby" | "recording" | "paused" | "stopped";
  take_index: number;
  takes: Array<RecordTakeStateResponse>;
  participants: Array<RecordParticipantStateResponse>;
  caps: Record<string, number>;
  host_offline_since_wall_ms?: number | null;
  host_last_beat_wall_ms?: number | null;
  pause_reason?: "host_reconnect" | null;
  host_offline_gap_ms?: number | null;
  room_tone?: RecordRoomToneRoundResponse | null;
  target:
    | RecordEndTargetResponse
    | RecordStartTargetResponse
    | RecordInsertTargetResponse
    | RecordReplaceTargetResponse;
  pre_roll?: RecordPreRollRoundResponse | null;
  pre_roll_enabled: boolean;
  video_enabled: boolean;
  recording_ms: number;
  countdown_left_ms: number;
  pre_roll_left_ms: number;
  start_blockers: Array<RecordStartBlockerResponse>;
  server_time_ns: number;
  watchers: number;
  timeline_start_sec?: number | null;
  comments: Array<RecordLiveCommentResponse>;
}

/** Reason host Start is currently blocked. */
export interface RecordStartBlockerResponse {
  code: "no_recorder" | "consent_pending";
  participant_id?: string | null;
  display_name?: string | null;
}

/** Insert-at-start landing target. */
export interface RecordStartTargetResponse {
  kind: "start";
}

/** Wire payload for ``GET /api/record/state``. */
export interface RecordStateResponse {
  version: number;
  session_id: string;
  state: "lobby" | "recording" | "paused" | "stopped";
  take_index: number;
  takes: Array<RecordTakeStateResponse>;
  participants: Array<RecordParticipantStateResponse>;
  caps: Record<string, number>;
  host_offline_since_wall_ms?: number | null;
  host_last_beat_wall_ms?: number | null;
  pause_reason?: "host_reconnect" | null;
  host_offline_gap_ms?: number | null;
  room_tone?: RecordRoomToneRoundResponse | null;
  target:
    | RecordEndTargetResponse
    | RecordStartTargetResponse
    | RecordInsertTargetResponse
    | RecordReplaceTargetResponse;
  pre_roll?: RecordPreRollRoundResponse | null;
  pre_roll_enabled: boolean;
  video_enabled: boolean;
  recording_ms: number;
  countdown_left_ms: number;
  pre_roll_left_ms: number;
  start_blockers: Array<RecordStartBlockerResponse>;
  server_time_ns: number;
  watchers: number;
  timeline_start_sec?: number | null;
  comments: Array<RecordLiveCommentResponse>;
  unlanded_take: boolean;
  unlanded_takes: number;
  unlanded_saving: number;
  unlanded_stalled: number;
  land_first_possible: boolean;
}

/** Take state inside a host record room snapshot. */
export interface RecordTakeStateResponse {
  take_index: number;
  session_start_wall_ms: number;
  session_start_iso: string;
  stopped_wall_ms?: number | null;
  pauses?: Array<RecordPauseEntryResponse>;
  consented_participant_ids: Array<string>;
  segment_reports?: Record<string, number>;
  excluded_segments?: Record<string, Array<number>>;
  video_left?: Record<string, number | null>;
  consent_windows?: Record<string, Array<RecordConsentWindowResponse>>;
  discarded?: boolean;
}

/** Candidate dialogue track for an ambiguous match. */
export interface RecordTrackCandidateResponse {
  track_id: string;
  label: string;
}

/** Track-matching status for one recorded participant. */
export interface RecordTrackMatchResponse {
  participant_id: string;
  display_name: string;
  role: string;
  status: "matched" | "new" | "ambiguous";
  track_id: string;
  track_label: string;
  reason: string;
  message: string;
  candidates: Array<RecordTrackCandidateResponse>;
}

/** Wire payload for ``GET /api/record/tracks``. */
export interface RecordTracksResponse {
  participants: Array<RecordTrackMatchResponse>;
}

/** Wire payload for ``POST /api/record/upload``, ``POST /api/rec/{token}/upload``, and ``POST /api/rec/{token}/upload/commit``. */
export interface RecordUploadPartResponse {
  acked: boolean;
  take_index: number;
  participant_id: string;
  segment_index: number;
  part_seq: number;
  file_ack: boolean;
  landed: boolean;
  land_failed: boolean;
  newly_acked: boolean;
  kind: string;
  land_conflict_reason?: string | null;
  clips?: Array<Record<string, unknown>> | null;
}

/** Wire payload for ``POST /api/rec/{token}/upload/presign``. */
export interface RecordUploadPresignResponse {
  mode: "direct" | "relay";
  url?: string | null;
  headers?: Record<string, string> | null;
  object_key?: string | null;
  expires_at_ms?: number | null;
}

/** Wire payload for ``DELETE /api/record/upload`` and ``DELETE /api/rec/{token}/upload``. */
export interface RecordUploadRevokedResponse {
  revoked: true;
  kind: "room_tone";
}

/** Upload status for one keeper segment. */
export interface RecordUploadSegmentStatusResponse {
  take_index: number;
  participant_id: string;
  segment_index: number;
  acked_parts: Array<number>;
  file_ack: boolean;
  join_offset_ms: number;
  landed: boolean;
  land_failed: boolean;
  expected_parts?: number | null;
  file_sha256?: string | null;
  byte_length?: number | null;
  clipping_regions?: Array<Array<number>> | null;
  clipping_truncated?: boolean | null;
  land_conflict_reason?: string | null;
}

/** Wire payload for ``GET /api/record/upload`` and ``GET /api/rec/{token}/upload``. */
export interface RecordUploadStatusResponse {
  session_id: string;
  segments: Array<RecordUploadSegmentStatusResponse>;
  room_tone_status: Array<RecordRoomToneStatusResponse>;
  removed_send?: RecordRemovedSendResponse | null;
  server_time_ns?: number | null;
}

/** Wire payload for ``POST /api/record/sessions/{session_id}/video/add``. */
export interface RecordVideoAddResponse {
  segments: Array<RecordVideoAddedSegmentResponse>;
}

export interface RecordVideoAddedSegmentResponse {
  take_index: number;
  segment_index: number;
  result: "added" | "waiting" | "failed";
  reason: string | null;
}

/** Wire payload for ``POST /api/record/sessions/{session_id}/video/delete``. */
export interface RecordVideoDeleteResponse {
  segments: Array<RecordVideoDeletedSegmentResponse>;
}

export interface RecordVideoDeletedSegmentResponse {
  take_index: number;
  segment_index: number;
  deleted: boolean;
}

/** Wire payload for ``POST /api/record/sessions/{session_id}/video/reveal``. */
export interface RecordVideoRevealResponse {
  revealed: boolean;
}

/** A take someone stopped being recorded in before Stop, and when on its clock. */
export interface RecordedUntil {
  take_index: number;
  recording_ms: number;
}

export interface RecoveryLinkSummary {
  id: string;
  token: string;
  url: string;
  expires_at: string | null;
}

export interface RefusedVideo {
  reason:
    | "host_away"
    | "store_unreachable"
    | "session_full"
    | "too_large"
    | "rejected";
  sec: number;
  takes: Array<number>;
  may_arrive: boolean;
}

export interface RelayCapacityReportResponse {
  state: string;
  limit?: string | null;
  share_count?: number | null;
  at_capacity: boolean;
  public_base_url?: string | null;
  summary: string;
}

export interface RemovedConsentWindow {
  start_wall_ms: number;
  end_wall_ms: number;
}

/** A removed person's row as the route answers it. */
export interface RemovedPerson {
  participant_id: string;
  display_name: string;
  display_label?: string;
  recorded_until: Array<RecordedUntil>;
  video: SessionVideo | null;
  inbox?: Array<RecordInboxItemResponse>;
  audio?: "can_refuse" | "refused" | null;
}

/** Only this sender's recording history, cut off at Stop or removal. */
export interface RemovedTakeTiming {
  session_start_wall_ms: number;
  stopped_wall_ms: number;
  pauses: Array<RemovedWallPause>;
  consent_windows: Record<string, Array<RemovedConsentWindow>>;
}

export interface RemovedWallPause {
  seq: number;
  pause_wall_ms: number;
  resume_wall_ms: number;
}

/** Wire payload for ``POST /api/project/restore-file``. */
export interface RestoredFileResponse {
  made_at: string;
  kept_as: string;
  needs_sync: boolean;
}

/** Wire payload for ``GET /api/review/{token}/peaks`` (512 loudness values 0..1, or ``[]``). */
export type ReviewPeaksResponse = Array<number>;

/** Wire payload for ``GET /api/review/{token}/project``. */
export interface ReviewProjectViewResponse {
  mode: "review";
  guest_mode: string;
  reads_transcript_words: boolean;
  video_enabled?: boolean;
  token: string;
  author: string;
  meta: GuestReviewMetaResponse;
  timeline_duration_sec: number;
  review_version: GuestReviewVersionResponse;
  frozen_review_view: boolean;
  link_follows_latest: boolean;
  sharing_paused?: boolean;
  paused_at?: string | null;
  newer_version?: GuestNewerVersionResponse | null;
  comments: Array<TimelineComment>;
  tracks: Array<TrackView>;
  capabilities: Array<string>;
  live_approval?: GuestLiveApprovalResponse | null;
  review_picture?: GuestReviewPictureResponse | null;
}

export interface RollBoundaryEdit {
  kind?: "roll";
  left_clip_id: string;
  right_clip_id: string;
  delta_sec: number;
}

export interface RollBoundaryTarget {
  kind?: "roll";
  left_clip_id: string;
  right_clip_id: string;
}

export interface RoomRestoreResponse {
  session_id: string;
  restored: Array<string>;
}

export interface RoomRevokeResponse {
  session_id: string;
  revoked: Array<string>;
  restorable_until?: string | null;
  restore_ms?: number | null;
  not_restorable?: number;
}

export interface RoomToneAsk {
  session_id: string;
  participant_id: string;
  track_id: string;
}

/** Room tone tiled under a muted span: this stretch of ``source_id``'s audio. ``source_id`` names a ``sources[]`` entry (a recorded room-tone bed); ``None`` is air sampled from the track's own media. */
export interface RoomToneFill {
  start_s: number;
  end_s: number;
  source_id?: string | null;
}

export interface Sections {
  art: Fact_Art_;
  audio: Fact_AudioFile_;
  chapters: Fact_list_FeedChapter__;
  credits: Fact_list_Credit__;
  transcripts: Fact_list_Transcript__;
  soundbites: Fact_list_Soundbite__;
}

/** Outcome of adding a segment during kit import. */
export interface SegmentAddResultResponse {
  status: "added" | "unchanged" | "new_version";
  id: string;
  version: number;
}

/** One piece of audio, placed relative to the start of the segment. */
export interface SegmentClip {
  audio: string;
  offset_sec: number;
  duration_sec: number;
  fade_in_ms?: number;
  fade_out_ms?: number;
  join_in_mode?: ClipJoinMode;
  lane?: number;
}

/** Healthy segment row in ``GET /api/segments`` and payload for ``GET /api/segments/{segment_id}``. */
export interface SegmentDetailResponse {
  schema_version?: 1;
  id: string;
  name: string;
  kind: "intro" | "outro" | "sponsor" | "sting" | "other";
  version?: number;
  role: TrackRole;
  fader_db?: number;
  duck_under_dialogue?: boolean;
  chapter_title?: string | null;
  clips: Array<SegmentClip>;
  transcript_words?: Array<SegmentWord> | null;
  media: Record<string, MediaEntry>;
  versions: Array<number>;
}

/** One ref row in ``GET /api/segments/drift``. */
export interface SegmentDriftRowResponse {
  ref: SegmentRef;
  state: "current" | "newer" | "changed" | "missing" | "damaged";
  library_version: number | null;
  clips: Array<string>;
  code?: string | null;
  problem?: string | null;
}

/** Wire payload for ``DELETE /api/segments/import/{staged_id}``. */
export interface SegmentImportCancelResponse {
  cancelled: string;
}

/** Wire payload for ``POST /api/segments/import/preview``. */
export interface SegmentImportPreviewResponse {
  token: string;
  name: string;
  kind: "intro" | "outro" | "sponsor" | "sting" | "other";
  duration_sec: number;
  clip_count: number;
  outcome: "added" | "unchanged" | "new_version";
  version: number;
  existing_id: string | null;
}

/** One shifted chapter in ``GET /api/segments/{segment_id}/insert-preview``. */
export interface SegmentInsertChapterMoveResponse {
  title: string;
  from: number;
  to: number;
}

/** One shifted comment in ``GET /api/segments/{segment_id}/insert-preview``. */
export interface SegmentInsertCommentMoveResponse {
  id: string;
  from: number;
  to: number;
}

/** Wire payload for ``GET /api/segments/{segment_id}/insert-preview``. */
export interface SegmentInsertPreviewResponse {
  dry_run: true;
  segment_id: string;
  segment_version: number;
  at: number;
  duration_sec: number;
  placement?: "ripple" | "own_lane" | null;
  timeline_duration_before_sec: number;
  timeline_duration_after_sec: number;
  clips_moved: number;
  clips_added: number;
  clips_from_segment: number;
  chapters_moved: Array<SegmentInsertChapterMoveResponse>;
  chapter_added: string | null;
  chapter_skipped?: string | null;
  comments_moved: Array<SegmentInsertCommentMoveResponse>;
  pending_edits_moved: number;
  tracks_added: Array<string>;
  tracks: Record<string, string>;
  timeline_revision?: string | null;
}

/** Where a clip came from in the segment library, kept so a later slice can see drift. ``content_sha256`` is the stored version's ``SegmentFile.content_sha256`` at insert time. */
export interface SegmentRef {
  segment_id: string;
  version: number;
  content_sha256: string;
}

/** Wire payload for ``DELETE /api/segments/{segment_id}``. */
export interface SegmentRemovedResponse {
  removed: string;
}

/** Wire payload for the read-only selected-clip segment update preview. */
export interface SegmentUpdatePreviewResponse {
  dry_run: true;
  clip_id: string;
  track_id: string;
  segment_id: string;
  segment_name: string;
  installed_version: number;
  target_version: number;
  installed_content_sha256: string;
  target_content_sha256: string;
  timeline_start: number;
  duration_sec: number;
  revision: string;
}

/** A transcript word, in seconds from the start of the segment. */
export interface SegmentWord {
  text: string;
  start: number;
  end: number;
}

export interface SelectTakeWire {
  suggestion: SessionSuggestionWire;
  selected_take: number;
}

export interface SessionAccessResponse {
  kind: "host" | "guest" | "agent";
  link_role?: "viewer" | "commenter" | "editor" | null;
}

/** Connected session client presence record. */
export interface SessionClientResponse {
  client_id: string;
  role: string;
  label: string | null;
  acked_server_seq: number;
  last_seen_ns: number;
  playhead_sec: number | null;
  meta: Record<string, unknown> | null;
  followers: number;
  access?: SessionAccessResponse | null;
  seat?: SessionSeatResponse | null;
}

/** ``Ack`` reply from ``POST /api/session/command``. */
export interface SessionCommandAckResponse {
  ok: true;
  type: "Ack";
  server_seq: number;
  snapshot: SessionStateResponse;
  command: SessionCommandEchoResponse;
}

/** ``Applied`` reply from ``POST /api/session/command``. */
export interface SessionCommandAppliedResponse {
  ok: true;
  type: "Applied";
  idempotent?: boolean | null;
  command: SessionCommandRowResponse;
  snapshot: SessionStateResponse;
  server_seq: number;
  author_client_id: string;
  roster_version: number;
}

/** Ephemeral command descriptor returned in ``Ack`` and ``Presence`` replies. */
export interface SessionCommandEchoResponse {
  command_id: string;
  client_id: string;
  client_seq: number | null;
  role: string;
  type: string;
  payload: Record<string, unknown>;
  causation_id: string | null;
}

/** ``Presence`` reply from ``POST /api/session/command``. */
export interface SessionCommandPresenceResponse {
  ok: true;
  type: "Presence";
  clients: Array<SessionClientResponse>;
  server_seq: number;
  server_time_ns: number;
  snapshot: SessionStateResponse;
  command: SessionCommandEchoResponse;
}

/** Journaled command row returned in ``Applied`` replies. */
export interface SessionCommandRowResponse {
  command_id: string;
  client_id: string;
  client_seq: number | null;
  role: string;
  type: string;
  payload: Record<string, unknown>;
  causation_id: string | null;
  server_seq: number;
  ts_ns: number;
}

/** Per-field LWW attribution record inside ``SessionStateResponse.fields``. */
export interface SessionFieldAttributionResponse {
  value: unknown;
  server_seq: number;
  client_id: string;
}

/** Public ``current`` window in ``GET /api/session-suggestion/hear`` (excludes ``wav``). */
export interface SessionHearPublicCurrentSideResponse {
  start_s: number;
  end_s: number;
}

/** Wire payload for ``GET /api/session-suggestion/hear`` (excludes ``wav`` and ``player``). */
export interface SessionHearPublicResponse {
  suggestion_id: string;
  kind: string;
  mode: "current" | "suggested" | "ab";
  take_index: number | null;
  pad_sec: number;
  current: SessionHearPublicCurrentSideResponse | null;
  suggested: SessionHearPublicSuggestedSideResponse | null;
  delta_s: number | null;
  removed_s: number | null;
  span_s: number | null;
  speech: Record<string, unknown> | null;
  speech_message: string | null;
}

/** Public ``suggested`` window in ``GET /api/session-suggestion/hear`` (excludes ``wav``). */
export interface SessionHearPublicSuggestedSideResponse {
  start_s: number;
  end_s: number;
  delta_s: number;
}

export interface SessionLandResult {
  session_id: string;
  clips: Array<Record<string, unknown>>;
  comments: Array<Record<string, unknown>>;
  staged: Array<Record<string, unknown>>;
  align_fallback: boolean;
  ingest_suggest: boolean;
  drift_ms: number | null;
  drift: Array<Record<string, unknown>>;
  deferred_rollbacks_pending: number | null;
  room_tone_asks: Array<RoomToneAsk>;
  conflicts: Array<LandConflictEntry>;
}

/** Wire payload for ``GET /api/session/meta``. */
export interface SessionMetaResponse {
  path: string;
  mtime_ns: number;
  size: number;
  exists: boolean;
  server_seq: number;
}

/** Timeline playback region inside ``SessionStateResponse``. */
export interface SessionRegionResponse {
  start_sec: number;
  end_sec: number;
}

export interface SessionSeatResponse {
  base: string;
  n: number;
}

/** Wire payload for ``GET /api/session/state``, ``POST /api/session/state``, and embedded snapshots. */
export interface SessionStateResponse {
  version: number;
  server_seq: number;
  updated_at_ns: number;
  last_command_id: string | null;
  last_client_id: string | null;
  last_role: string | null;
  fields: Record<string, SessionFieldAttributionResponse>;
  playhead_sec: number;
  is_playing: boolean;
  audition_mode: string;
  region: SessionRegionResponse | null;
  source: string | null;
  track_id: string | null;
  query: string | null;
  match_index: number | null;
  selection: Record<string, unknown> | null;
  agent_selection_seq: number;
  agent_audition?: AgentAuditionResponse | null;
  viewer_mute: Record<string, boolean>;
  solo_tracks: Record<string, boolean>;
  tier: string | null;
  dry_run: boolean;
  wav: string | null;
  compare_segments: Array<Record<string, unknown>> | null;
  clients: Array<SessionClientResponse>;
  origin: string;
  available: boolean;
  server_time_ns?: number | null;
  roster_version?: number | null;
}

export interface SessionSuggestionWire {
  id: string;
  kind: "insert" | "replace";
  session_id: string;
  session_number: number;
  at_sec: number | null;
  anchor: InsertAnchorWire | null;
  end_anchor: InsertAnchorWire | null;
  from_sec: number | null;
  to_sec: number | null;
  track_ids: Array<string>;
  track_follows: Record<string, string>;
  takes: Array<StagedTakeWire>;
  room_tone: Array<StagedRoomToneWire>;
  selected_take: number | null;
  status: "pending" | "skipped" | "accepted";
}

export interface SessionTakeRowWire {
  take_index: number;
  duration_s: number;
  tracks: Array<TakeTrackWire>;
  word_count: number | null;
  speech_text: string | null;
  chosen: boolean;
  default: boolean;
  acceptable: boolean;
  refusal: TakeRefusalWire | null;
}

export interface SessionTakesWire {
  suggestion_id: string;
  kind: "insert" | "replace";
  status: "pending" | "skipped" | "accepted";
  selectable: boolean;
  selected_take: number | null;
  default_take: number | null;
  takes: Array<SessionTakeRowWire>;
}

/** One person's camera video in a session, in seconds. A discarded take is left out of every sum; its files are still listed in ``unused``. */
export interface SessionVideo {
  saved_sec: number;
  arriving_sec: number;
  sending_sec: number;
  held: Array<HeldVideo>;
  not_agreed_sec: number;
  unfinished_sec: number;
  failed_sec: number;
  refused: Array<RefusedVideo>;
  unused: Array<UnusedVideo>;
}

export interface SetEdit {
  op?: "set";
  key: string;
  value: string | number | boolean | Array<string>;
  link?: boolean;
}

export interface ShareDeliveryCheckResponse {
  ok: boolean;
  delivery_ready: boolean;
  url?: string | null;
  scheme?: string | null;
  is_https: boolean;
  is_loopback: boolean;
  reachable: boolean;
  http_status?: number | null;
  code: string;
  message: string;
  hint?: string | null;
  relay_capacity: RelayCapacityReportResponse;
  tls_fingerprint_sha256?: string | null;
}

/** Wire payload for ``POST /api/shares/deliver``. */
export interface ShareDeliveryResponse {
  ok?: boolean | null;
  delivery_ready?: boolean | null;
  url?: string | null;
  role?: string | null;
  code?: string | null;
  delivery?: ShareDeliveryCheckResponse | null;
  relay_capacity?: RelayCapacityReportResponse | null;
  share?: HostShareRowResponse | null;
  qr_text?: string | null;
  qr_svg?: string | null;
  lan_launch?: LanLaunchSummaryResponse | null;
  error?: string | null;
  hint?: string | null;
  status?: string | null;
  proposal_ids?: Array<string> | null;
  summary?: string | null;
  message?: string | null;
  duplicate_of?: string | null;
}

/** Wire payload for ``GET /api/shares/{share_token}/qr``. */
export interface ShareQrResponse {
  token: string;
  url?: string | null;
  role?: string | null;
  svg?: string | null;
  delivery: ShareDeliveryCheckResponse;
}

export interface ShareRestoreResponse {
  restored: boolean;
  token: string;
}

export interface ShareRevokeResponse {
  revoked: boolean;
  token: string;
  restorable_until?: string | null;
  restore_ms?: number | null;
}

export interface ShowChoice {
  id: string;
  title: string;
}

export interface ShowNoteBulletProposal {
  id: string;
  kind?: "bullet" | "link_callout";
  at_sec: number;
  clock: string;
  text: string;
  source_quote?: string | null;
  status?: "pending" | "accepted" | "rejected";
  grounding_issues?: Array<GroundingIssue>;
  grounded?: boolean;
  created_at: string;
  decided_at?: string | null;
  author?: string;
  removed?: boolean;
}

export interface ShowSuggestion {
  language: string;
  hosts: Array<Credit>;
}

export interface SilenceIslandWire {
  start: number;
  end: number;
  duration: number;
  midpoint: number;
}

export interface SlotJobSnapshot {
  id: string;
  retry_of?: string;
  item_id?: string;
  agent_run?: boolean;
  automatic?: boolean;
  project_path: string;
  from_step: string | null;
  only_step: string | null;
  kind:
    | "pipeline"
    | "render_preview"
    | "storage_release"
    | "storage_restore"
    | "storage_sync"
    | "bounce"
    | "daw_export"
    | "export"
    | "analyze"
    | "split_speakers"
    | "video_export"
    | "video_collect"
    | "video_sync"
    | "video_import"
    | "video_relink"
    | "video_frame"
    | "debleed"
    | "agent";
  label: string | null;
  tool_id: string | null;
  status: string;
  current: number | null;
  total: number | null;
  message: string | null;
  error: string | null;
  error_code: string | null;
  error_model: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  last_progress_at: number | null;
  elapsed_sec: number;
  unattended: boolean;
  skip_steps: Array<string>;
  steps: Array<StepTimingView>;
  step_progress?: StepProgress;
}

export interface Soundbite {
  title: string;
  start: number;
  end: number;
}

/** ``[start_s, end_s)`` in source-media seconds. */
export interface SourceSpan {
  start_s: number;
  end_s: number;
}

/** Wire payload for ``GET /api/speaker/doctor``. */
export interface SpeakerDoctorResponse {
  available_backends: Array<string>;
  recommended: string | null;
}

/** Mute region created or updated by a speaker-split lane move. */
export interface SpeakerLaneMuteRegionResponse {
  start_s: number;
  end_s: number;
  fade_out_ms: number;
  fade_in_ms: number;
}

/** Wire payload for ``POST /api/speaker/move-lane-span``. */
export interface SpeakerMoveLaneSpanResponse {
  from_lane: string;
  to_lane: string;
  source_start: number;
  source_end: number;
  mute_region: SpeakerLaneMuteRegionResponse;
  words_moved: number;
  history_head_id?: string | null;
}

/** Wire payload for ``POST /api/speaker/split``. */
export interface SpeakerSplitResponse {
  job: SlotJobSnapshot | BootstrapJobSnapshot;
}

export interface StagedCommentWire {
  id: string;
  body: string;
  author: string;
  recording_ms: number;
  timeline_offset_s: number;
}

export interface StagedRoomToneWire {
  track_id: string;
  track_label: string;
  source_id: string;
  path: string;
  duration_s: number;
  sample_rate: number;
  channels: number;
}

export interface StagedTakeWire {
  take_index: number;
  track_id: string;
  track_label: string;
  segment_index: number;
  source_id: string;
  offset_s: number;
  duration_s: number;
  comments: Array<StagedCommentWire>;
}

export interface StepProgress {
  step: string;
  unit: "tracks" | "items" | "seconds";
  current: number;
  total: number;
  fraction: number;
  eta_sec: number | null;
}

export interface StepReuse {
  reused: number;
  recomputed: number;
}

export interface StepTimingView {
  name: string;
  status: string;
  elapsed_sec: number;
  error: string | null;
  summary: string | null;
  reuse?: StepReuse;
}

export interface StorageBucketCheckResponse {
  name: string;
  reachable: boolean;
}

export interface StorageBucketRemovedResponse {
  removed: boolean;
}

/** One connected bucket: where it is, never its key. */
export interface StorageBucketResponse {
  name: string;
  bucket: string;
  endpoint_url: string;
  region: string;
  has_key: boolean;
}

export interface StorageBucketSavedResponse {
  name: string;
  has_key: boolean;
}

export interface StorageFiles {
  here: FileTally;
  copied: FileTally;
  changed: FileTally;
  failed: FileTally;
  cloud_only: FileTally;
  missing: FileTally;
  outside: FileTally;
  kept_for_picture: FileTally;
  freeable_bytes: number;
  last_checked_at: string | null;
}

export interface StorageJobRef {
  id: string;
  kind: "storage_sync" | "storage_restore" | "storage_release";
  verify_only: boolean;
  automatic: boolean;
}

export interface StorageJobStartedResponse {
  job_id: string;
}

export interface StorageModeResponse {
  applied: boolean;
  changed: boolean;
}

/** ``GET /api/project/storage``: the status, its problems and this computer's buckets. */
export interface StoragePanelResponse {
  status: StorageReportWire;
  problems: Array<FileProblem>;
  free_bytes: number | null;
  freeable_count: number;
  buckets: Array<StorageBucketResponse>;
  secrets_file: string | null;
  can_manage_keys: boolean;
  recording_open: boolean;
  job: StorageJobRef | null;
  other_copy: string | null;
}

export interface StorageReportWire {
  stored_mode: string;
  effective_mode: string;
  target: string | null;
  byo_profile: string | null;
  workspace_id: string | null;
  warnings: Array<string>;
  reason: string | null;
  files: StorageFiles;
}

export interface TakeRefusalWire {
  code: string;
  message: string;
}

export interface TakeTrackWire {
  track_id: string;
  track_label: string;
  duration_s: number;
  segments: number;
}

/** Review feedback anchored to the session/timeline clock (and source recordings). */
export interface TimelineComment {
  id: string;
  body: string;
  author: string;
  created_at: string;
  updated_at?: string | null;
  timeline_start: number;
  timeline_end?: number | null;
  timeline_spans?: Array<RangeInterval>;
  track_ids?: Array<string>;
  source_anchors?: Array<CommentSourceAnchor>;
  anchored_revision?: string | null;
  audio_removed?: boolean;
  time_mentions?: Array<CommentTimeMention>;
  action_items?: Array<CommentActionItem>;
  replies?: Array<CommentReply>;
  resolved?: boolean;
  resolved_at?: string | null;
  resolved_by?: string | null;
  review_version_id?: string | null;
  edit_decision_id?: string | null;
}

export interface TimelineSpanWire {
  start: number;
  end: number;
}

export interface TimingStep {
  at: number;
  delta_sec: number;
  quiet?: QuietSpan | null;
}

/** One way to resolve a finding, and the tool that does it. */
export interface TopologyActionWire {
  id: "replace_with_solo_file" | "extract_with_peer" | "mute_one_copy";
  label: string;
  recommended: boolean;
  tool: string;
  note: string | null;
}

export interface TopologyFindingWire {
  kind: "combined_call_recording" | "duplicate";
  track_id: string;
  peer_id: string;
  message: string;
  actions: Array<TopologyActionWire>;
  preview: TopologyPreviewWire;
}

export interface TopologyPreviewWire {
  track_id: string;
  clips: Array<PreviewClipWire>;
}

export interface TopologySummaryWire {
  pair_count: number;
  finding_count: number;
}

export interface TopologyWindowWire {
  clock: "timeline";
  start: number;
  end: number;
  truncated: boolean;
}

export type TrackRole = "dialogue" | "music" | "sfx" | "intro" | "outro";

/** Top-level wire report returned by ``TrackTopologyService.report``. */
export interface TrackTopologyReport {
  schema: "track_topology.v1";
  window: TopologyWindowWire;
  pairs: Array<PairTopologyWire>;
  findings: Array<TopologyFindingWire>;
  summary: TopologySummaryWire;
}

export interface TrackView {
  range_media_seal?: string;
  timeline_empty?: boolean;
  id: string;
  label: string;
  role: string;
  speaker?: string | null;
  gain_db?: number;
  balance_stale?: boolean | null;
  balance_ungated?: boolean | null;
  balance_measured_lufs?: number | null;
  fader_db?: number;
  muted?: boolean;
  duration_sec?: number | null;
  fx_count?: number;
  stem_is_fresh?: boolean | null;
  has_source_audio?: boolean;
  transcribed?: boolean;
  transcript_stale?: boolean;
  media_path?: string | null;
  speaker_split_id?: string | null;
  speaker_audio_sec?: number | null;
  room_tone_kind?: "none" | "recorded" | "extracted";
  missing_cleaned_files?: Array<"debleed" | "gate_fill">;
}

export interface Transcript {
  format: "VTT" | "SRT" | "TXT";
  language: string;
}

/** One written file entry in ``POST /api/transcript/export``. */
export interface TranscriptExportFileResponse {
  format: string;
  path: string;
  name: string;
  bytes: number;
  language: string;
  written: boolean;
  current: boolean;
}

/** Wire payload for ``POST /api/transcript/export``. */
export interface TranscriptExportResponse {
  language: string;
  turns: number;
  duration_sec: number;
  preview: Array<TranscriptPreviewTurnResponse>;
  cue_sample: string | null;
  files: Array<TranscriptExportFileResponse>;
  text: string | null;
}

/** Wire payload for ``GET /api/transcript/language-status``. */
export interface TranscriptLanguageStatusResponse {
  language: string | null;
  stale_tracks: Array<TranscriptStaleTrackResponse>;
  edited_stale_tracks: Array<TranscriptStaleTrackResponse>;
}

/** One preview turn in ``POST /api/transcript/export``. */
export interface TranscriptPreviewTurnResponse {
  speaker: string;
  start_sec: number;
  text: string;
}

/** The host's reply to marking the check done. Guests never get the History step. */
export interface TranscriptRefineStampView {
  status: "pending" | "done" | "waived";
  clear: boolean;
  stale: boolean;
  mode: "require" | "waive_unattended" | "off";
  fingerprint: string;
  source?: string | null;
  notes?: string;
  updated_at?: string | null;
  hint?: string | null;
  low_confidence_words: number;
  low_confidence_threshold: number;
  history_head_id?: string | null;
}

/** The transcript check as the Review stage reads it. */
export interface TranscriptRefineStatusView {
  status: "pending" | "done" | "waived";
  clear: boolean;
  stale: boolean;
  mode: "require" | "waive_unattended" | "off";
  fingerprint: string;
  source?: string | null;
  notes?: string;
  updated_at?: string | null;
  hint?: string | null;
  low_confidence_words: number;
  low_confidence_threshold: number;
}

/** Wire payload for ``POST /api/transcript/refine/waive``. */
export interface TranscriptRefineWaiveResponse {
  status: "waived";
  updated_at: string;
  source: string;
  notes: string;
  transcript_fingerprint: string;
  history_head_id?: string | null;
}

/** One replacement row; field order is the wire key order. */
export interface TranscriptReplacementMatch {
  track_id: string;
  source_id: string | null;
  start_word_index: number;
  end_word_index: number;
  before: string;
  after: string;
  start: number;
  end: number;
  retimes_words: boolean;
}

/** The replacement preview; field order is the wire key order. */
export interface TranscriptReplacementPreview {
  matches: Array<TranscriptReplacementMatch>;
  count: number;
  skipped_words: number;
  preview_token: string;
}

/** One track whose recorded language differs from the requested language. */
export interface TranscriptStaleTrackResponse {
  track_id: string;
  name: string;
  recorded: string;
}

/** Wire payload for ``GET /api/transcript/vocabulary`` and ``PUT /api/transcript/vocabulary``. */
export interface TranscriptVocabularyResponse {
  terms: Array<string>;
  guest_names: Array<string>;
  show_title: string | null;
  prompt_limit: number | null;
  prompt_primer: string;
  revision: string | null;
  needs_retranscription: boolean;
  edited_tracks: Array<string>;
}

export interface TrimBoundaryEdit {
  kind?: "trim";
  clip_id: string;
  edge: "in" | "out";
  mode?: EditMode;
  source_sec: number;
}

/** A clip edge to trim. ``mode`` decides its limits: a gap trim also stops at the neighbouring clip on the timeline. The token is minted for one mode. */
export interface TrimBoundaryTarget {
  kind?: "trim";
  clip_id: string;
  edge: "in" | "out";
  mode?: EditMode;
}

export type TunnelPhase =
  | "connecting"
  | "connected"
  | "disconnected"
  | "reconnecting"
  | "failed"
  | "stopped";

/** ``LIMITED`` is a tunnel that is up while the relay holds some links back (too many live links, or this month's allowance used); it needs no retry, only a plain explanation. ``OFF`` is a tunnel stopped on purpose, or online sharing set up but never started. ``NOT_SET_UP`` is a local-only host: no relay settings and no tunnel has ever reported, so the dialog shows nothing. */
export type TunnelState =
  | "online"
  | "limited"
  | "connecting"
  | "reconnecting"
  | "offline"
  | "off"
  | "not_set_up";

/** Wire payload for ``GET /api/tunnel/status``. */
export interface TunnelStatusResponse {
  schema: number;
  phase?: TunnelPhase | null;
  state: TunnelState;
  relay_host?: string | null;
  public_base_url?: string | null;
  share_count?: number | null;
  reason?: string | null;
  reason_kind?: FailureKind | null;
  reason_code?: string | null;
  limit?: string | null;
  video_budget?: string | null;
  retry_at?: number | null;
  since?: number | null;
  updated_at?: number | null;
  support_url?: string | null;
}

export interface UnavailableWaveformEntry {
  status?: "unavailable";
  reason: string;
}

export interface UnsetEdit {
  op?: "unset";
  key: string;
}

export interface UnusableKit {
  id: string;
  name: string;
  version: number;
  missing: number;
  problem: string;
}

/** One held segment the project does not use. ``file`` is relative to the project folder. */
export interface UnusedVideo {
  kind: "not_added" | "discarded" | "damaged" | "unreadable";
  take_index: number;
  segment_index: number;
  sec: number;
  size_bytes: number;
  file: string;
}

export interface UploadChunkDone {
  rel_path: string;
  filename: string;
  bytes: number;
  duration_sec: number;
  complete: true;
  upload_id: string;
}

export interface UploadChunkPending {
  complete: false;
  upload_id: string;
  chunks_received: number;
  total_chunks: number;
  bytes: number;
}

export interface UploadChunkStaged {
  complete: true;
  upload_id: string;
  stage_id: string;
  filename: string;
  bytes: number;
  duration_sec: number;
  cut_off: CutOff | null;
  one_side: boolean;
  sample_rate: number | null;
  channels: number | null;
}

export interface VideoCacheEvictionResponse {
  evicted_quick_fps: Array<string>;
  skipped_active_quick_fps: Array<string>;
  skipped_unsafe_entries: Array<string>;
  bytes_freed: number;
  bytes_before: number;
  bytes_after: number;
  budget_bytes: number;
  export_pieces_bytes_freed?: number;
}

export interface VideoCameraMediaResponse {
  media_id: string;
  source_id: string;
  kind: string;
  label?: string | null;
  display_path: string;
  storage_mode?: string | null;
  quick_fp?: string | null;
  size_bytes?: number | null;
  duration_sec?: number | null;
  width?: number | null;
  height?: number | null;
  rotation?: 0 | 90 | 180 | 270 | null;
  display_width?: number | null;
  display_height?: number | null;
  codec?: string | null;
  file_state?: "present" | "changed" | "missing" | "released";
  outside_project?: boolean;
  synced: boolean;
  proposed?: VideoCameraProposedPlaceResponse | null;
  sync: Array<VideoCameraSyncSummaryResponse>;
}

/** What the import would do. ``ready`` is false while a file or the disk stops it. */
export interface VideoCameraPreflightResponse {
  ready: boolean;
  files: Array<VideoPreflightFileResponse>;
  source_bytes: number;
  copy_bytes: number;
  preview_bytes: number;
  free_bytes?: number | null;
  enough_space?: boolean | null;
  same_time?: boolean;
  sound_bytes?: number;
  people?: Array<VideoPlannedPersonResponse>;
}

export interface VideoCameraPrepareResponse {
  quick_fp: string;
  state: "idle" | "building" | "ready" | "failed" | "cancelled";
  done: number;
  total: number;
  failed?: number;
  error_code?: string | null;
  dropped?: number;
  missing_file?: string | null;
}

/** Where only its timecode puts a file. The show doesn't use it before someone takes it. */
export interface VideoCameraProposedPlaceResponse {
  lead_source_id: string;
  starts_at_sec: number;
}

export interface VideoCameraRemoveResponse {
  camera_id: string;
  label: string;
  media_ids: Array<string>;
  camera_removed: boolean;
}

export interface VideoCameraResponse {
  camera_id: string;
  label: string;
  follows_track_id: string;
  wide: boolean;
  media: Array<VideoCameraMediaResponse>;
}

export interface VideoCameraSyncItemResponse {
  camera_id: string;
  media_id: string;
  lead_source_id: string;
  method: string;
  confidence: number;
  offset_sec: number;
  synced: boolean;
  detail: string;
}

export interface VideoCameraSyncResponse {
  results: Array<VideoCameraSyncItemResponse>;
}

export interface VideoCameraSyncSummaryResponse {
  id: string;
  lead_source_id: string;
  offset_sec: number;
  drift_ppm: number;
  lip_offset_ms: number;
  method: string;
  confidence: number;
  confirmed: boolean;
  synced: boolean;
}

/** Where the edited show reads one camera's files. ``spans`` rows are show start, show end, index into ``files``, second in that file, and file seconds per show second. */
export interface VideoCameraTimelineResponse {
  camera_id: string;
  synced: boolean;
  files: Array<string>;
  spans: Array<[number, number, number, number, number]>;
}

export interface VideoCamerasResponse {
  visible?: boolean;
  cameras?: Array<VideoCameraResponse>;
}

export interface VideoChapterGroupResponse {
  group_key: string;
  camera_family: "gopro" | "chapter_suffix" | "single";
  file_paths: Array<string>;
  file_sizes: Array<number>;
}

export interface VideoCollectCountsResponse {
  apply: boolean;
  would_collect: number;
  collected: number;
  inside: number;
  offline: number;
  changed: number;
  not_file: number;
  no_space: number;
  failed: number;
  failures: number;
  bytes_to_copy: number;
  bytes_copied: number;
  free_bytes?: number | null;
}

export interface VideoCompleteResponse {
  state: string;
}

export interface VideoExportReadinessResponse {
  visible?: boolean;
  preset_id?:
    | "youtube_4k"
    | "youtube_1080p"
    | "social_vertical"
    | "social_square"
    | "social_portrait";
  status?: "ready" | "blocked" | "warning";
  blockers?: Array<string>;
  warnings?: Array<string>;
  master_audio_present?: boolean;
  unsynced_cameras?: number;
  missing_media_count?: number;
  estimated_output_bytes?: number;
  required_disk_bytes?: number;
  available_disk_bytes?: number;
  encoder_tier?: "hw" | "openh264" | "none";
  encoder_name?: string | null;
  duration_sec?: number;
  fps?: FrameRateResponse | null;
  camera_fps?: FrameRateResponse | null;
  episode_blockers?: Array<string>;
}

export interface VideoFolderDiscoveryResponse {
  vendor: "riverside" | "zoom" | "squadcast" | "zencastr" | "unknown";
  folder: string;
  people: Array<VideoFolderPersonResponse>;
  unmatched_paths: Array<string>;
  scanned_files: number;
  truncated?: boolean;
}

export interface VideoFolderPersonResponse {
  speaker_label: string;
  audio_paths: Array<string>;
  video_paths: Array<string>;
  chapter_groups: Array<VideoChapterGroupResponse>;
  suggested_track_id?: string | null;
  new_person_refusal?: string | null;
}

export interface VideoHandoffExportResponse {
  format: "otio" | "fcpxml";
  output_relpath: string;
  handoff_digest: string;
  bytes_written: number;
  video_clip_count: number;
  audio_clip_count: number;
  marker_count: number;
  duration_sec: number;
}

export interface VideoManifestResponse {
  schema_version: number;
  audience: string;
  quick_fp: string;
  duration_sec: number;
  tiers: Record<string, Array<VideoManifestSegmentResponse>>;
  sprites: Array<VideoManifestSpriteResponse>;
  stills: Array<VideoManifestStillResponse>;
  dropped: number;
}

export interface VideoManifestSegmentResponse {
  index: number;
  start_sec: number;
  end_sec: number;
  byte_size: number;
  asset_key: string;
}

export interface VideoManifestSpriteResponse {
  sheet_index: number;
  byte_size: number;
  asset_key: string;
}

export interface VideoManifestStillResponse {
  pts_ms: number;
  byte_size: number;
  asset_key: string;
}

export interface VideoOtherPreviewsClearResponse {
  bytes_freed: number;
  episodes_not_reached: number;
}

/** The previews of the other episodes. ``counted_bytes`` of them count against the ``budget_bytes`` of ``/api/video/storage``. The drives of ``episodes_not_counted`` more didn't answer. */
export interface VideoOtherPreviewsResponse {
  episodes: number;
  bytes: number;
  freeable_bytes: number;
  counted_bytes: number;
  episodes_not_counted: number;
}

export interface VideoPartStoredResponse {
  stored: true;
}

/** A part for the host's page (#6041): ``ticket`` stands in for a bucket's URL. */
export interface VideoPartTicket {
  n: number;
  content_length: number;
  ticket: string;
}

export interface VideoPartUrl {
  n: number;
  url: string;
  content_length: number;
  headers: Record<string, string>;
}

/** The parts go over a data channel to the host's page, which puts them (#6041). */
export interface VideoPeerPresignResponse {
  mode: "peer";
  state: string;
  checksum: "sha256";
  part_bytes: number;
  part_count: number;
  expires_at_ms: number;
  uploaded: Array<number>;
  parts: Array<VideoPartTicket>;
}

/** The files, or the one folder, as an import and a scan take them. */
export interface VideoPickSelectedResponse {
  paths: Array<string>;
}

export interface VideoPlannedPersonResponse {
  label: string;
  files: Array<number>;
}

export interface VideoPreflightFileResponse {
  path: string;
  size_bytes: number;
  duration_sec?: number | null;
  display_width?: number | null;
  display_height?: number | null;
  codec?: string | null;
  storage_mode?: "reference" | "clone" | "copy" | null;
  copy_bytes: number;
  preview_bytes: number;
  refusal?: string | null;
  sound_note?: string | null;
}

export interface VideoPrepareResponse {
  visible?: boolean;
  cameras?: Array<VideoCameraPrepareResponse>;
}

export interface VideoPresignResponse {
  mode: "direct" | "unavailable";
  state?: string | null;
  checksum?: "sha256" | "md5" | null;
  part_bytes?: number | null;
  part_count?: number | null;
  expires_at_ms?: number | null;
  uploaded?: Array<number> | null;
  parts?: Array<VideoPartUrl> | null;
}

export interface VideoProxyStorageResponse {
  visible?: boolean;
  redirected_for_cloud_sync?: boolean;
  cloud_sync_provider?: string | null;
  budget_bytes?: number;
  volume_total_bytes?: number;
  volume_free_bytes?: number;
  total_used_bytes?: number;
  reclaimable_bytes?: number;
  pinned_bytes?: number;
  over_budget?: boolean;
  entry_count?: number;
  proxies_540p_bytes?: number;
  proxies_360p_bytes?: number;
  proxies_1080p_bytes?: number;
  sprites_bytes?: number;
  stills_bytes?: number;
  other_bytes?: number;
  export_pieces_bytes?: number;
  export_pieces_in_use?: boolean;
}

export interface VideoSegmentStatus {
  take_index: number;
  segment_index: number;
  state: string;
  file_ack: boolean;
  landed: boolean;
  land_failed: boolean;
  reason: string | null;
  file_sha256: string;
  byte_length: number;
  kept: boolean;
  on_host: boolean;
}

export interface VideoStatusResponse {
  segments: Array<VideoSegmentStatus>;
}

export interface VideoStillResponse {
  quick_fp: string;
  asset_key: string;
  pts_ms: number;
  byte_size: number;
  cached: boolean;
  within_budget: boolean;
}

/** ``picture`` rows are show start, show end, the lead camera (null: no picture), and the cameras tiled beside it. ``stand_ins`` rows are show start, show end, and the camera that a live switch shows there when none of its own has a picture. They cover where one has none. */
export interface VideoTimelineResponse {
  visible?: boolean;
  cameras?: Array<VideoCameraTimelineResponse>;
  picture?: Array<[number, number, string | null, Array<string>]>;
  stand_ins?: Array<[number, number, string | null]>;
}

/** The mix trim a warm measured and the status of each side it pre-rendered. */
export interface WarmPreviewResult {
  trim_db: number;
  sides: Record<string, "ready" | "unavailable" | "failed">;
}

export interface WaveformLevel {
  spp: number;
  bins: number;
}

export interface WaveformSnapWindow {
  track_id: string;
  start: number;
  end: number;
  timeline_mode: boolean;
  preview: InaudibleCutPreview | null;
  islands: Array<SilenceIslandWire>;
  ticks: Array<number>;
}

export interface WaveformStatusResult {
  format_version: number;
  media: Record<
    string,
    ReadyWaveformEntry | GeneratingWaveformEntry | UnavailableWaveformEntry
  >;
}

/** Field order is the wire key order. */
export interface WordTimingContext {
  target: WordTimingTargetWire;
  expected_token: string;
  word: Record<string, unknown>;
  neighbors: Array<WordTimingNeighbor>;
  media: Record<string, unknown>;
  window: Record<string, unknown>;
  warnings: Array<string>;
  transcript_gate: boolean;
}

/** Field order is the wire key order. */
export interface WordTimingNeighbor {
  word_index: number;
  text: string;
  start: number;
  end: number;
}

/** A target on the wire: ``end_word_index`` only for a run. */
export interface WordTimingTargetWire {
  track_id: string;
  source_id: string | null;
  word_index: number;
  end_word_index?: number;
}

/** Typed 2xx JSON responses keyed by FastAPI ``METHOD /path``. */
export interface ApiRouteResponses {
  readonly "DELETE /api/bootstrap/models/{model_id}": BootstrapUninstallModelResponse;
  readonly "DELETE /api/comments/{comment_id}": CommentDeletedResult;
  readonly "DELETE /api/diagnostics/outbox/{entry_id}": DiagnosticsOutboxDeleteResponse;
  readonly "DELETE /api/import/inbox/{inbox_id}": ImportInboxDropResponse;
  readonly "DELETE /api/kits/import/{staged_id}": KitImportCancelResponse;
  readonly "DELETE /api/media/upload/{batch_id}": MediaUploadCancelResponse;
  readonly "DELETE /api/projects/recent": RecentProjectForgetResponse;
  readonly "DELETE /api/rec/{token}/upload": RecordUploadRevokedResponse;
  readonly "DELETE /api/record/sessions/{session_id}/recovery-link/{participant_id}": RecordRevokedRecoveryLinksResponse;
  readonly "DELETE /api/record/upload": RecordUploadRevokedResponse;
  readonly "DELETE /api/review-approvals": HostLiveApprovalResponse;
  readonly "DELETE /api/review/{token}/approval": GuestLiveApprovalResponse;
  readonly "DELETE /api/review/{token}/daw/media/upload/{batch_id}": MediaUploadCancelResponse;
  readonly "DELETE /api/segments/import/{staged_id}": SegmentImportCancelResponse;
  readonly "DELETE /api/segments/{segment_id}": SegmentRemovedResponse;
  readonly "DELETE /api/storage/buckets/{name}": StorageBucketRemovedResponse;
  readonly "DELETE /api/transcript/glossary/{entry_id}": GlossaryRemoveResponse;
  readonly "DELETE /api/video/overlays/files/{copy_id}": OverlayCopyResponse;
  readonly "GET /api/bootstrap/status": BootstrapStatusResponse;
  readonly "GET /api/bootstrap/status-job": BootstrapJobStatusResponse;
  readonly "GET /api/clips/{clip_id}/bleed": ClipBleedInspection;
  readonly "GET /api/deliver/status": DeliverStatusResponse;
  readonly "GET /api/diagnostics": DiagnosticsMetaResponse;
  readonly "GET /api/diagnostics/outbox": DiagnosticsOutboxListResponse;
  readonly "GET /api/diagnostics/report-status": DiagnosticsReportStatusResponse;
  readonly "GET /api/document/comments":
    | DocumentCommentsSnapshotBodyResponse
    | DocumentResyncSnapshotResponse;
  readonly "GET /api/document/state":
    | DocumentFullSnapshotBodyResponse
    | DocumentPatchSnapshotBodyResponse
    | DocumentResyncSnapshotResponse;
  readonly "GET /api/export/daw/formats": DawExportFormatsResponse;
  readonly "GET /api/export/deliverables/status": ExportDeliverablesStatusResponse;
  readonly "GET /api/export/files": ExportFilesListResponse;
  readonly "GET /api/features": FeaturesManifestResponse;
  readonly "GET /api/feed": FeedServedResponse;
  readonly "GET /api/feed/grounded-copy": GroundedCopyListResponse;
  readonly "GET /api/handoff/page-token": HandoffPageTokenResponse;
  readonly "GET /api/handoff/ping": HandoffPingResponse;
  readonly "GET /api/health": HealthResponse;
  readonly "GET /api/history/diff":
    | EmptyHistoryDiffResult
    | PopulatedHistoryDiffResult;
  readonly "GET /api/history/preview": HistoryPreviewViewResponse;
  readonly "GET /api/host-mcp/activity": HostMcpActivityResponse;
  readonly "GET /api/kits": Array<
    KitSummaryRowResponse | DamagedKitRowResponse
  >;
  readonly "GET /api/kits/offer": KitOffer;
  readonly "GET /api/pipeline/config": PipelineConfigResponse;
  readonly "GET /api/pipeline/status": PipelineStatusResponse;
  readonly "GET /api/pipeline/steps": PipelineStepsResponse;
  readonly "GET /api/project": ProjectView | ProjectProjectionPatchResponse;
  readonly "GET /api/project/damaged-file": DamagedFileResponse;
  readonly "GET /api/project/meta": ProjectMetaResponse;
  readonly "GET /api/project/other-versions": Array<OtherVersionResponse>;
  readonly "GET /api/project/prosody": ProsodyOverlayReport;
  readonly "GET /api/project/storage": StoragePanelResponse;
  readonly "GET /api/project/topology": TrackTopologyReport;
  readonly "GET /api/projects/recent": RecentProjectsResponse;
  readonly "GET /api/proxy/manifest": HostProxyManifestResponse;
  readonly "GET /api/rec/{token}/bootstrap":
    | RecordBootstrapLiveResponse
    | RecordBootstrapRecoveryResponse;
  readonly "GET /api/rec/{token}/features": FeaturesManifestResponse;
  readonly "GET /api/rec/{token}/ice-servers": RecordIceServersResponse;
  readonly "GET /api/rec/{token}/upload": RecordUploadStatusResponse;
  readonly "GET /api/rec/{token}/video/segments": VideoStatusResponse;
  readonly "GET /api/record/ice-servers": RecordIceServersResponse;
  readonly "GET /api/record/sessions": RecordSessionsListResponse;
  readonly "GET /api/record/sessions/{session_id}/host-video": HostVideoStatusResponse;
  readonly "GET /api/record/state": RecordStateResponse;
  readonly "GET /api/record/tracks": RecordTracksResponse;
  readonly "GET /api/record/upload": RecordUploadStatusResponse;
  readonly "GET /api/review-approvals": HostLiveApprovalResponse;
  readonly "GET /api/review/{token}/approval": GuestLiveApprovalResponse;
  readonly "GET /api/review/{token}/daw/audition-context": GuestAuditionContextResponse;
  readonly "GET /api/review/{token}/daw/deliver/status": GuestDeliverStatusResponse;
  readonly "GET /api/review/{token}/daw/document/state": GuestDocumentStateResponse;
  readonly "GET /api/review/{token}/daw/edit-impact":
    | GuestEditImpactResponse
    | GuestEditImpactMarkdownResponse;
  readonly "GET /api/review/{token}/daw/export/files":
    | GuestExportFilesResponse
    | GuestExportFilesRevisionResponse;
  readonly "GET /api/review/{token}/daw/export/jobs/{job_id}": GuestJobEnvelopeResponse;
  readonly "GET /api/review/{token}/daw/export/status": GuestJobsStatus;
  readonly "GET /api/review/{token}/daw/meta": GuestProjectMetaResponse;
  readonly "GET /api/review/{token}/daw/pipeline/jobs/{job_id}": GuestJobEnvelopeResponse;
  readonly "GET /api/review/{token}/daw/pipeline/status": GuestJobsStatus;
  readonly "GET /api/review/{token}/daw/project":
    | ProjectView
    | ProjectProjectionPatchResponse;
  readonly "GET /api/review/{token}/daw/proxy/manifest": GuestProxyManifestResponse;
  readonly "GET /api/review/{token}/daw/render-preview/{job_id}": GuestJobEnvelopeResponse;
  readonly "GET /api/review/{token}/daw/social-clips": GuestSocialClipsResponse;
  readonly "GET /api/review/{token}/daw/speaker/jobs/{job_id}": GuestJobEnvelopeResponse;
  readonly "GET /api/review/{token}/daw/speaker/status": GuestJobsStatus;
  readonly "GET /api/review/{token}/daw/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/review/{token}/daw/transcript/vocabulary": GuestTranscriptVocabularyResponse;
  readonly "GET /api/review/{token}/daw/waveform-snap": WaveformSnapWindow;
  readonly "GET /api/review/{token}/daw/waveform/status": WaveformStatusResult;
  readonly "GET /api/review/{token}/features": FeaturesManifestResponse;
  readonly "GET /api/review/{token}/feed": FeedServedResponse;
  readonly "GET /api/review/{token}/peaks": ReviewPeaksResponse;
  readonly "GET /api/review/{token}/project": ReviewProjectViewResponse;
  readonly "GET /api/segments": Array<
    SegmentDetailResponse | DamagedSegmentRowResponse
  >;
  readonly "GET /api/segments/drift": Array<SegmentDriftRowResponse>;
  readonly "GET /api/segments/updates/preview": SegmentUpdatePreviewResponse;
  readonly "GET /api/segments/{segment_id}": SegmentDetailResponse;
  readonly "GET /api/segments/{segment_id}/insert-preview": SegmentInsertPreviewResponse;
  readonly "GET /api/session-suggestion/hear": SessionHearPublicResponse;
  readonly "GET /api/session-suggestion/takes": SessionTakesWire;
  readonly "GET /api/session/meta": SessionMetaResponse;
  readonly "GET /api/session/state": SessionStateResponse;
  readonly "GET /api/shares": HostSharesListResponse;
  readonly "GET /api/shares/activity": DelegatedSharingActivityResponse;
  readonly "GET /api/shares/approvals": DelegatedSharingApprovalsResponse;
  readonly "GET /api/shares/{share_token}/qr": ShareQrResponse;
  readonly "GET /api/speaker/doctor": SpeakerDoctorResponse;
  readonly "GET /api/transcript/glossary": GlossaryListResponse;
  readonly "GET /api/transcript/language-status": TranscriptLanguageStatusResponse;
  readonly "GET /api/transcript/precorrect/report":
    | PrecorrectReportAvailableResponse
    | PrecorrectReportUnavailableResponse;
  readonly "GET /api/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/transcript/vocabulary": TranscriptVocabularyResponse;
  readonly "GET /api/tunnel/status": TunnelStatusResponse;
  readonly "GET /api/video/cameras": VideoCamerasResponse;
  readonly "GET /api/video/captions/cues": CaptionCuesResponse;
  readonly "GET /api/video/export/readiness": VideoExportReadinessResponse;
  readonly "GET /api/video/manifest/{quick_fp}": VideoManifestResponse;
  readonly "GET /api/video/openh264/status": OpenH264StatusResponse;
  readonly "GET /api/video/overlays": OverlayListResponse;
  readonly "GET /api/video/overlays/files/{copy_id}": OverlayCopyResponse;
  readonly "GET /api/video/prepare": VideoPrepareResponse;
  readonly "GET /api/video/still/{quick_fp}": VideoStillResponse;
  readonly "GET /api/video/storage": VideoProxyStorageResponse;
  readonly "GET /api/video/storage/others": VideoOtherPreviewsResponse;
  readonly "GET /api/video/timeline": VideoTimelineResponse;
  readonly "GET /api/waveform-snap": WaveformSnapWindow;
  readonly "GET /api/waveform/status": WaveformStatusResult;
  readonly "GET /auth/login": AuthLoginOptionsResponse;
  readonly "GET /auth/me": AuthMeResponse;
  readonly "GET /auth/providers": AuthProvidersResponse;
  readonly "GET /mcp/{token}": McpEndpointDiscoveryResponse;
  readonly "PATCH /api/comments/{comment_id}": CommentResponse;
  readonly "POST /api/bootstrap/cancel": BootstrapJobResponse;
  readonly "POST /api/bootstrap/run": BootstrapRunResponse;
  readonly "POST /api/boundary/audition": BoundaryAudition;
  readonly "POST /api/boundary/context": BoundaryContext;
  readonly "POST /api/comments": CommentResponse;
  readonly "POST /api/comments/{comment_id}/actions/{action_id}/done": CommentActionItemResult;
  readonly "POST /api/comments/{comment_id}/replies": CommentReplyResult;
  readonly "POST /api/diagnostics/bundle": DiagnosticsBundleResponse;
  readonly "POST /api/diagnostics/outbox": DiagnosticsOutboxEntryResponse;
  readonly "POST /api/diagnostics/outbox/{entry_id}/cancel": DiagnosticsOutboxEntryResponse;
  readonly "POST /api/diagnostics/outbox/{entry_id}/discard-local": DiagnosticsOutboxEntryResponse;
  readonly "POST /api/diagnostics/outbox/{entry_id}/retry": DiagnosticsOutboxEntryResponse;
  readonly "POST /api/diagnostics/submit": DiagnosticsSubmitResponse;
  readonly "POST /api/document/command": DocumentCommandResponse;
  readonly "POST /api/document/level-profile/cancel": ProfileWarmCancelResult;
  readonly "POST /api/document/level-profile/warm": ProfileWarmResult;
  readonly "POST /api/export/bounce": ExportJobStartedResponse;
  readonly "POST /api/export/daw": DawExportStarted;
  readonly "POST /api/export/deliverables": ExportJobStartedResponse;
  readonly "POST /api/export/deliverables/settings":
    | ExportSettingsAvailable
    | ExportSettingsUnavailable;
  readonly "POST /api/export/files/reveal": ExportFileRevealResponse;
  readonly "POST /api/export/files/save-copy": ExportFileSaveCopyResponse;
  readonly "POST /api/feed/edit": FeedServedResponse;
  readonly "POST /api/feed/grounded-copy/check": GroundedCopyCheckResponse;
  readonly "POST /api/feed/grounded-copy/decide": GroundedCopyDecideResponse;
  readonly "POST /api/feed/write": FeedServedResponse;
  readonly "POST /api/handoff/cancel": HandoffCancelResponse;
  readonly "POST /api/handoff/record-invite-keys": HandoffRecordInviteKeysResponse;
  readonly "POST /api/kits": KitAddResultResponse;
  readonly "POST /api/kits/apply": KitApplyResponse;
  readonly "POST /api/kits/import": KitImportCommitResponse;
  readonly "POST /api/kits/import/preview": KitImportPreviewResponse;
  readonly "POST /api/media/upload":
    | UploadChunkDone
    | UploadChunkStaged
    | UploadChunkPending;
  readonly "POST /api/pending-preview/warm": WarmPreviewResult;
  readonly "POST /api/pipeline/analyze": PipelineJobResponse;
  readonly "POST /api/pipeline/cancel": PipelineJobResponse;
  readonly "POST /api/pipeline/render-preview": PipelineJobResponse;
  readonly "POST /api/pipeline/retry": PipelineJobResponse;
  readonly "POST /api/pipeline/run": PipelineJobResponse;
  readonly "POST /api/pipeline/setup-run": PipelineSetupRunResponse;
  readonly "POST /api/project/close": ProjectCloseResponse;
  readonly "POST /api/project/create": ProjectPathNameResponse;
  readonly "POST /api/project/move": ProjectMoveResponse;
  readonly "POST /api/project/open": ProjectPathNameResponse;
  readonly "POST /api/project/pick":
    | ProjectPickSelectedResponse
    | ProjectPickCancelledResponse
    | ProjectPickUnavailableResponse;
  readonly "POST /api/project/pick-folder":
    | FolderPickSelectedResponse
    | ProjectPickCancelledResponse
    | ProjectPickUnavailableResponse;
  readonly "POST /api/project/restore-file": RestoredFileResponse;
  readonly "POST /api/project/reveal": ProjectRevealResponse;
  readonly "POST /api/project/storage/copy": StorageJobStartedResponse;
  readonly "POST /api/project/storage/fetch": StorageJobStartedResponse;
  readonly "POST /api/project/storage/free": StorageJobStartedResponse;
  readonly "POST /api/project/storage/mode": StorageModeResponse;
  readonly "POST /api/projects/recent/duplicate": ProjectPathNameResponse;
  readonly "POST /api/projects/recent/reveal": ProjectRevealResponse;
  readonly "POST /api/rec/{token}/upload": RecordUploadPartResponse;
  readonly "POST /api/rec/{token}/upload/commit": RecordUploadPartResponse;
  readonly "POST /api/rec/{token}/upload/exclude": RecordExclusionResponse;
  readonly "POST /api/rec/{token}/upload/presign": RecordUploadPresignResponse;
  readonly "POST /api/rec/{token}/video/segments/complete": VideoCompleteResponse;
  readonly "POST /api/rec/{token}/video/segments/presign":
    | VideoPresignResponse
    | VideoPeerPresignResponse;
  readonly "POST /api/record/assign-track": RecordAssignTrackResponse;
  readonly "POST /api/record/call-health": CallHealthResponse;
  readonly "POST /api/record/command": RecordSnapshotResponse;
  readonly "POST /api/record/discard-take": RecordDiscardTakeResponse;
  readonly "POST /api/record/land": RecordLandResultSummary;
  readonly "POST /api/record/sessions/{session_id}/host-video": HostVideoOpenedResponse;
  readonly "POST /api/record/sessions/{session_id}/host-video/{take_index}/{segment_index}/finish": HostVideoGrownResponse;
  readonly "POST /api/record/sessions/{session_id}/land": SessionLandResult;
  readonly "POST /api/record/sessions/{session_id}/recovery-link": RecordRecoveryLinkResponse;
  readonly "POST /api/record/sessions/{session_id}/refuse-removed-audio": RecordRefuseRemovedAudioResponse;
  readonly "POST /api/record/sessions/{session_id}/video/add": RecordVideoAddResponse;
  readonly "POST /api/record/sessions/{session_id}/video/delete": RecordVideoDeleteResponse;
  readonly "POST /api/record/sessions/{session_id}/video/reveal": RecordVideoRevealResponse;
  readonly "POST /api/record/upload": RecordUploadPartResponse;
  readonly "POST /api/record/upload/exclude": RecordExclusionResponse;
  readonly "POST /api/review/{token}/approval": GuestLiveApprovalResponse;
  readonly "POST /api/review/{token}/comments": CommentResponse;
  readonly "POST /api/review/{token}/comments/{comment_id}/actions/{action_id}/done": CommentActionItemResult;
  readonly "POST /api/review/{token}/comments/{comment_id}/replies": CommentReplyResult;
  readonly "POST /api/review/{token}/daw/boundary/context": BoundaryContext;
  readonly "POST /api/review/{token}/daw/document/command": GuestDocumentCommandResponse;
  readonly "POST /api/review/{token}/daw/export": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/export/jobs/{job_id}/cancel": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/media/upload":
    | UploadChunkDone
    | UploadChunkStaged
    | UploadChunkPending;
  readonly "POST /api/review/{token}/daw/pipeline/jobs/{job_id}/cancel": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/pipeline/run": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/render-preview": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/speaker/jobs/{job_id}/cancel": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;
  readonly "POST /api/review/{token}/daw/speaker/split": GuestJobEnvelopeResponse;
  readonly "POST /api/review/{token}/daw/transcript/export": GuestTranscriptExportResponse;
  readonly "POST /api/review/{token}/daw/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/review/{token}/daw/transcript/refine/waive": TranscriptRefineStatusView;
  readonly "POST /api/review/{token}/daw/transcript/replacement-preview": TranscriptReplacementPreview;
  readonly "POST /api/review/{token}/daw/transcript/word-timing-context": WordTimingContext;
  readonly "POST /api/review/{token}/feed/edit": FeedServedResponse;
  readonly "POST /api/review/{token}/feed/write": FeedServedResponse;
  readonly "POST /api/segments": SegmentAddResultResponse;
  readonly "POST /api/segments/import": SegmentAddResultResponse;
  readonly "POST /api/segments/import/preview": SegmentImportPreviewResponse;
  readonly "POST /api/session-suggestion/select-take": SelectTakeWire;
  readonly "POST /api/session-suggestion/warm": WarmPreviewResult;
  readonly "POST /api/session/command":
    | SessionCommandAckResponse
    | SessionCommandPresenceResponse
    | SessionCommandAppliedResponse;
  readonly "POST /api/session/state": SessionStateResponse;
  readonly "POST /api/shares": HostShareResponse;
  readonly "POST /api/shares/approvals": DelegatedSharingApprovalResponse;
  readonly "POST /api/shares/approvals/{grant_id}/revoke": DelegatedSharingApprovalResponse;
  readonly "POST /api/shares/deliver": ShareDeliveryResponse;
  readonly "POST /api/shares/deliver-record": RecordInviteDeliveryResponse;
  readonly "POST /api/shares/network-viewer": NetworkViewerLaunchResponse;
  readonly "POST /api/shares/record": HostRecordRoomResponse;
  readonly "POST /api/shares/record/{source_token}/replace": HostShareResponse;
  readonly "POST /api/shares/rooms/{session_id}/restore": RoomRestoreResponse;
  readonly "POST /api/shares/rooms/{session_id}/revoke": RoomRevokeResponse;
  readonly "POST /api/shares/{share_token}/listen-undo": HostListenUndoResponse;
  readonly "POST /api/shares/{share_token}/listen-update": HostListenUpdateResponse;
  readonly "POST /api/shares/{share_token}/pause": HostShareResponse;
  readonly "POST /api/shares/{share_token}/restore": ShareRestoreResponse;
  readonly "POST /api/shares/{share_token}/revoke": ShareRevokeResponse;
  readonly "POST /api/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;
  readonly "POST /api/speaker/split": SpeakerSplitResponse;
  readonly "POST /api/storage/buckets": StorageBucketSavedResponse;
  readonly "POST /api/storage/buckets/{name}/check": StorageBucketCheckResponse;
  readonly "POST /api/transcript/export": TranscriptExportResponse;
  readonly "POST /api/transcript/glossary": GlossaryAddResponse;
  readonly "POST /api/transcript/glossary/suggest": GlossarySuggestionResponse;
  readonly "POST /api/transcript/refine/done": TranscriptRefineStampView;
  readonly "POST /api/transcript/refine/waive": TranscriptRefineWaiveResponse;
  readonly "POST /api/transcript/replacement-preview": TranscriptReplacementPreview;
  readonly "POST /api/transcript/word-timing-context": WordTimingContext;
  readonly "POST /api/video/cameras/collect": VideoCollectCountsResponse;
  readonly "POST /api/video/cameras/collect/run": ExportJobStartedResponse;
  readonly "POST /api/video/cameras/discover-folder": VideoFolderDiscoveryResponse;
  readonly "POST /api/video/cameras/import/run": ExportJobStartedResponse;
  readonly "POST /api/video/cameras/pick":
    | VideoPickSelectedResponse
    | ProjectPickCancelledResponse
    | ProjectPickUnavailableResponse;
  readonly "POST /api/video/cameras/preflight": VideoCameraPreflightResponse;
  readonly "POST /api/video/cameras/relink/run": ExportJobStartedResponse;
  readonly "POST /api/video/cameras/sync": VideoCameraSyncResponse;
  readonly "POST /api/video/cameras/sync/run": ExportJobStartedResponse;
  readonly "POST /api/video/cameras/sync/timecode": VideoCameraSyncResponse;
  readonly "POST /api/video/cameras/{camera_id}/auto-reframe": AutoReframeResponse;
  readonly "POST /api/video/cameras/{camera_id}/relink/run": ExportJobStartedResponse;
  readonly "POST /api/video/cameras/{camera_id}/remove": VideoCameraRemoveResponse;
  readonly "POST /api/video/captions/file": CaptionFileResponse;
  readonly "POST /api/video/export/handoff": VideoHandoffExportResponse;
  readonly "POST /api/video/export/render": ExportJobStartedResponse;
  readonly "POST /api/video/export/social-clip/render": ExportJobStartedResponse;
  readonly "POST /api/video/export/social-clips/render": ExportJobStartedResponse;
  readonly "POST /api/video/openh264/disable": OpenH264MutationResponse;
  readonly "POST /api/video/openh264/enable": OpenH264MutationResponse;
  readonly "POST /api/video/openh264/uninstall": OpenH264MutationResponse;
  readonly "POST /api/video/overlays/files": OverlayFileResponse;
  readonly "POST /api/video/overlays/pick":
    | OverlayPickSelectedResponse
    | ProjectPickCancelledResponse
    | ProjectPickUnavailableResponse;
  readonly "POST /api/video/prepare": VideoPrepareResponse;
  readonly "POST /api/video/prepare/cancel": VideoPrepareResponse;
  readonly "POST /api/video/shots/auto-frame/run": ExportJobStartedResponse;
  readonly "POST /api/video/storage/evict": VideoCacheEvictionResponse;
  readonly "POST /api/video/storage/others/clear": VideoOtherPreviewsClearResponse;
  readonly "POST /auth/agent-credential": AgentCredentialResponse;
  readonly "POST /auth/logout": AuthLogoutResponse;
  readonly "POST /auth/magic-link": AuthMagicLinkResponse;
  readonly "POST /auth/passkey/login/begin": PasskeyLoginBeginResponse;
  readonly "POST /auth/passkey/login/finish": AuthSessionResponse;
  readonly "POST /auth/passkey/register/begin": PasskeyRegisterBeginResponse;
  readonly "POST /auth/passkey/register/finish": PasskeyRegisterFinishResponse;
  readonly "POST /auth/password/login": AuthSessionResponse;
  readonly "POST /auth/password/register": AuthSessionResponse;
  readonly "PUT /api/pipeline/config": PipelineConfigResponse;
  readonly "PUT /api/record/sessions/{session_id}/host-video/{take_index}/{segment_index}": HostVideoGrownResponse;
  readonly "PUT /api/record/video/part": VideoPartStoredResponse;
  readonly "PUT /api/review/{token}/daw/transcript/vocabulary": GuestTranscriptVocabularyResponse;
  readonly "PUT /api/transcript/vocabulary": TranscriptVocabularyResponse;
}
