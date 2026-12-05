/** Generated from FastAPI OpenAPI schema by scripts/export_api_types.py — do not edit by hand. Run `make schema-export`. */

export interface Art {
  src: string;
  alt: string;
}

export interface AudioFile {
  mime: string;
  bytes: number;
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

export interface DawExportStarted {
  job_id: string;
  job: Record<string, unknown>;
}

export interface Derived {
  kind?: "derived";
  rule: string;
}

export interface EditFix {
  kind?: "edit";
  edit: SetEdit | UnsetEdit;
}

/** What a trim, delete, cut or paste does to the time after it. ``ripple`` closes or opens time on every dialogue track (and the edited track), so speakers stay in sync. ``gap`` leaves silence or overwrites in place and moves nothing else. */
export type EditMode = "ripple" | "gap";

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

export interface Inherited {
  kind?: "inherited";
  from: string;
}

/** Only a person can supply the value for ``key``; a surface asks, then sends a set. */
export interface InputFix {
  kind?: "input";
  key: string;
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

export interface RangeInterval {
  start: number;
  end: number;
}

export interface ReadyShow {
  kind?: "ready";
  id: string;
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

export interface Transcript {
  format: "VTT" | "SRT" | "TXT";
  language: string;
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

/** Typed 2xx JSON responses keyed by FastAPI ``METHOD /path``. */
export interface ApiRouteResponses {
  readonly "DELETE /api/bootstrap/models/{model_id}": BootstrapUninstallModelResponse;
  readonly "DELETE /api/comments/{comment_id}": CommentDeletedResult;
  readonly "DELETE /api/kits/import/{staged_id}": KitImportCancelResponse;
  readonly "GET /api/bootstrap/status": BootstrapStatusResponse;
  readonly "GET /api/bootstrap/status-job": BootstrapJobStatusResponse;
  readonly "GET /api/feed": FeedServedResponse;
  readonly "GET /api/host-mcp/activity": HostMcpActivityResponse;
  readonly "GET /api/kits": Array<
    KitSummaryRowResponse | DamagedKitRowResponse
  >;
  readonly "GET /api/kits/offer": KitOffer;
  readonly "GET /api/review/{token}/daw/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/shares": HostSharesListResponse;
  readonly "GET /api/speaker/doctor": SpeakerDoctorResponse;
  readonly "GET /api/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/tunnel/status": TunnelStatusResponse;
  readonly "PATCH /api/comments/{comment_id}": CommentResponse;
  readonly "POST /api/bootstrap/cancel": BootstrapJobResponse;
  readonly "POST /api/bootstrap/run": BootstrapRunResponse;
  readonly "POST /api/boundary/audition": BoundaryAudition;
  readonly "POST /api/boundary/context": BoundaryContext;
  readonly "POST /api/comments": CommentResponse;
  readonly "POST /api/comments/{comment_id}/actions/{action_id}/done": CommentActionItemResult;
  readonly "POST /api/comments/{comment_id}/replies": CommentReplyResult;
  readonly "POST /api/export/daw": DawExportStarted;
  readonly "POST /api/export/deliverables/settings":
    | ExportSettingsAvailable
    | ExportSettingsUnavailable;
  readonly "POST /api/feed/edit": FeedServedResponse;
  readonly "POST /api/feed/write": FeedServedResponse;
  readonly "POST /api/kits": KitAddResultResponse;
  readonly "POST /api/kits/apply": KitApplyResponse;
  readonly "POST /api/kits/import": KitImportCommitResponse;
  readonly "POST /api/kits/import/preview": KitImportPreviewResponse;
  readonly "POST /api/review/{token}/daw/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/review/{token}/daw/transcript/refine/waive": TranscriptRefineStatusView;
  readonly "POST /api/shares": HostShareResponse;
  readonly "POST /api/shares/record": HostRecordRoomResponse;
  readonly "POST /api/shares/record/{source_token}/replace": HostShareResponse;
  readonly "POST /api/shares/rooms/{session_id}/restore": RoomRestoreResponse;
  readonly "POST /api/shares/rooms/{session_id}/revoke": RoomRevokeResponse;
  readonly "POST /api/shares/{share_token}/restore": ShareRestoreResponse;
  readonly "POST /api/shares/{share_token}/revoke": ShareRevokeResponse;
  readonly "POST /api/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;
  readonly "POST /api/speaker/split": SpeakerSplitResponse;
  readonly "POST /api/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/transcript/refine/reopen": TranscriptRefineStatusView;
}
