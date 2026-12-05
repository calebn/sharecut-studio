/** Generated from FastAPI OpenAPI schema by scripts/export_api_types.py — do not edit by hand. Run `make schema-export`. */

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

export interface ChooseShow {
  kind?: "choose";
  shows: Array<ShowChoice>;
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
}

/** Wire payload for ``POST /api/comments`` and ``PATCH /api/comments/{comment_id}``. */
export interface CommentResponse {
  comment: TimelineComment;
}

export interface Credit {
  name: string;
  role: string;
  group?: string | null;
  img?: string | null;
  href?: string | null;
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

/** Wire payload for ``POST /api/export/files/reveal``. */
export interface ExportFileRevealResponse {
  revealed: boolean;
}

/** Wire payload for ``GET /api/export/files``. */
export interface ExportFilesListResponse {
  files: Array<ExportedFileRowResponse>;
  archive: ExportArchiveInfoResponse | null;
  folder?: string | null;
}

/** Wire payload for ``POST /api/export/bounce`` and ``POST /api/export/deliverables``. */
export interface ExportJobStartedResponse {
  job_id: string;
  job: SlotJobSnapshot | BootstrapJobSnapshot;
}

export interface ExportMasterTarget {
  integrated_lufs: number;
  true_peak_db: number;
  lra: number;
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
    | "daw";
  label: string;
  bytes: number;
  current: boolean;
  format?: string | null;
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

export interface Finding {
  key: string | null;
  severity: "blocker" | "warn" | "info";
  platform: string | null;
  message: string;
  fix: EditFix | InputFix | CommandFix | null;
}

/** Selected folder path from ``POST /api/project/pick-folder``. */
export interface FolderPickSelectedResponse {
  folder: string;
}

export interface GeneratingWaveformEntry {
  status?: "generating";
}

/** Wire payload for ``POST /api/handoff/cancel``. */
export interface HandoffCancelResponse {
  ok: true;
}

/** Wire payload for ``GET /api/handoff/ping``. */
export interface HandoffPingResponse {
  instance: string;
  protocol: number;
  serves: boolean;
  mcp: boolean;
  version: string;
}

/** Wire payload for ``GET /api/health``. */
export interface HealthResponse {
  ok: true;
}

export interface HostMcpActivityResponse {
  mounted: boolean;
  last_request_at: string | null;
  age_seconds: number | null;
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
  token: string;
  url?: string | null;
  kind: string;
  role?: string | null;
  record_role?: string | null;
  session_id?: string | null;
  guest_mode?: string | null;
  docs_role?: string | null;
  mcp_url?: string | null;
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
  missing: number;
  usable: boolean;
  problem?: string | null;
}

export interface LandConflictEntry {
  take_index: number;
  participant_id: string;
  segment_index: number;
  reason: string;
}

export interface Measured {
  kind?: "measured";
  file: string;
}

export interface MediaEntry {
  sha256: string;
  bytes: number;
}

export interface Minted {
  kind?: "minted";
  at: string;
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

/** Wire payload for ``POST /api/project/reveal`` and ``POST /api/projects/recent/reveal``. */
export interface ProjectRevealResponse {
  revealed: boolean;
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
  conflicts?: Array<LandConflictEntry> | null;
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

export interface SetEdit {
  op?: "set";
  key: string;
  value: string | number | boolean | Array<string>;
  link?: boolean;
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
  project_path: string;
  from_step: string | null;
  only_step: string | null;
  kind:
    | "pipeline"
    | "render_preview"
    | "bounce"
    | "daw_export"
    | "export"
    | "analyze"
    | "split_speakers"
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

/** Review feedback anchored to the session/timeline clock. */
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

export type TrackRole = "dialogue" | "music" | "sfx" | "intro" | "outro";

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
  target: WordTimingTarget;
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

export interface WordTimingTarget {
  track_id: string;
  source_id: string | null;
  word_index: number;
}

/** Typed 2xx JSON responses keyed by FastAPI ``METHOD /path``. */
export interface ApiRouteResponses {
  readonly "DELETE /api/bootstrap/models/{model_id}": BootstrapUninstallModelResponse;
  readonly "DELETE /api/comments/{comment_id}": CommentDeletedResult;
  readonly "DELETE /api/diagnostics/outbox/{entry_id}": DiagnosticsOutboxDeleteResponse;
  readonly "DELETE /api/import/inbox/{inbox_id}": ImportInboxDropResponse;
  readonly "DELETE /api/kits/import/{staged_id}": KitImportCancelResponse;
  readonly "DELETE /api/projects/recent": RecentProjectForgetResponse;
  readonly "DELETE /api/segments/import/{staged_id}": SegmentImportCancelResponse;
  readonly "DELETE /api/segments/{segment_id}": SegmentRemovedResponse;
  readonly "GET /api/bootstrap/status": BootstrapStatusResponse;
  readonly "GET /api/bootstrap/status-job": BootstrapJobStatusResponse;
  readonly "GET /api/diagnostics": DiagnosticsMetaResponse;
  readonly "GET /api/diagnostics/outbox": DiagnosticsOutboxListResponse;
  readonly "GET /api/diagnostics/report-status": DiagnosticsReportStatusResponse;
  readonly "GET /api/export/daw/formats": DawExportFormatsResponse;
  readonly "GET /api/export/files": ExportFilesListResponse;
  readonly "GET /api/features": FeaturesManifestResponse;
  readonly "GET /api/feed": FeedServedResponse;
  readonly "GET /api/handoff/ping": HandoffPingResponse;
  readonly "GET /api/health": HealthResponse;
  readonly "GET /api/history/diff":
    | EmptyHistoryDiffResult
    | PopulatedHistoryDiffResult;
  readonly "GET /api/host-mcp/activity": HostMcpActivityResponse;
  readonly "GET /api/kits": Array<
    KitSummaryRowResponse | DamagedKitRowResponse
  >;
  readonly "GET /api/kits/offer": KitOffer;
  readonly "GET /api/pipeline/config": PipelineConfigResponse;
  readonly "GET /api/pipeline/status": PipelineStatusResponse;
  readonly "GET /api/pipeline/steps": PipelineStepsResponse;
  readonly "GET /api/project/meta": ProjectMetaResponse;
  readonly "GET /api/project/prosody": ProsodyOverlayReport;
  readonly "GET /api/projects/recent": RecentProjectsResponse;
  readonly "GET /api/review/{token}/daw/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/segments": Array<
    SegmentDetailResponse | DamagedSegmentRowResponse
  >;
  readonly "GET /api/segments/drift": Array<SegmentDriftRowResponse>;
  readonly "GET /api/segments/{segment_id}": SegmentDetailResponse;
  readonly "GET /api/segments/{segment_id}/insert-preview": SegmentInsertPreviewResponse;
  readonly "GET /api/session-suggestion/hear": SessionHearPublicResponse;
  readonly "GET /api/session-suggestion/takes": SessionTakesWire;
  readonly "GET /api/session/meta": SessionMetaResponse;
  readonly "GET /api/session/state": SessionStateResponse;
  readonly "GET /api/shares": HostSharesListResponse;
  readonly "GET /api/speaker/doctor": SpeakerDoctorResponse;
  readonly "GET /api/transcript/language-status": TranscriptLanguageStatusResponse;
  readonly "GET /api/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/transcript/vocabulary": TranscriptVocabularyResponse;
  readonly "GET /api/tunnel/status": TunnelStatusResponse;
  readonly "GET /api/waveform-snap": WaveformSnapWindow;
  readonly "GET /api/waveform/status": WaveformStatusResult;
  readonly "GET /auth/login": AuthLoginOptionsResponse;
  readonly "GET /auth/me": AuthMeResponse;
  readonly "GET /auth/providers": AuthProvidersResponse;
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
  readonly "POST /api/export/bounce": ExportJobStartedResponse;
  readonly "POST /api/export/daw": DawExportStarted;
  readonly "POST /api/export/deliverables": ExportJobStartedResponse;
  readonly "POST /api/export/deliverables/settings":
    | ExportSettingsAvailable
    | ExportSettingsUnavailable;
  readonly "POST /api/export/files/reveal": ExportFileRevealResponse;
  readonly "POST /api/feed/edit": FeedServedResponse;
  readonly "POST /api/feed/write": FeedServedResponse;
  readonly "POST /api/handoff/cancel": HandoffCancelResponse;
  readonly "POST /api/kits": KitAddResultResponse;
  readonly "POST /api/kits/apply": KitApplyResponse;
  readonly "POST /api/kits/import": KitImportCommitResponse;
  readonly "POST /api/kits/import/preview": KitImportPreviewResponse;
  readonly "POST /api/media/upload": UploadChunkDone | UploadChunkPending;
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
  readonly "POST /api/project/reveal": ProjectRevealResponse;
  readonly "POST /api/projects/recent/duplicate": ProjectPathNameResponse;
  readonly "POST /api/projects/recent/reveal": ProjectRevealResponse;
  readonly "POST /api/review/{token}/daw/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/review/{token}/daw/transcript/refine/waive": TranscriptRefineStatusView;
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
  readonly "POST /api/shares/record": HostRecordRoomResponse;
  readonly "POST /api/shares/record/{source_token}/replace": HostShareResponse;
  readonly "POST /api/shares/rooms/{session_id}/restore": RoomRestoreResponse;
  readonly "POST /api/shares/rooms/{session_id}/revoke": RoomRevokeResponse;
  readonly "POST /api/shares/{share_token}/restore": ShareRestoreResponse;
  readonly "POST /api/shares/{share_token}/revoke": ShareRevokeResponse;
  readonly "POST /api/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;
  readonly "POST /api/speaker/split": SpeakerSplitResponse;
  readonly "POST /api/transcript/export": TranscriptExportResponse;
  readonly "POST /api/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/transcript/refine/reopen": TranscriptRefineStatusView;
  readonly "POST /api/transcript/refine/waive": TranscriptRefineWaiveResponse;
  readonly "POST /api/transcript/replacement-preview": TranscriptReplacementPreview;
  readonly "POST /api/transcript/word-timing-context": WordTimingContext;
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
  readonly "PUT /api/transcript/vocabulary": TranscriptVocabularyResponse;
}
