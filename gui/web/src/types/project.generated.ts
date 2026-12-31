/** Generated from podcast_mcp/gui/schemas.py — do not edit by hand. Run `make schema-export`. */

export interface BootstrapCancelRequest {
  job_id?: string | null;
}

/** Studio model downloads for Whisper, RNNoise, the word aligner and the speaker model. */
export interface BootstrapRunRequest {
  components?: Array<string> | null;
  whisper_model?: string | null;
  force?: boolean;
}

export interface BounceRequestBody {
  exact_range?: ExactRangeTarget | null;
  path: string;
  track_ids?: Array<string> | null;
  start_s?: number | null;
  end_s?: number | null;
  formats?: Array<string> | null;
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

/** Occurrence-owned automatic attenuation choices bound to exact recording bytes. */
export interface ClipBleedRestore {
  source_sha256: string;
  regions: Array<SourceSpan>;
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

export interface CommentActionDoneRequest {
  path: string;
  done?: boolean;
  by: string;
}

export interface CommentCreateRequest {
  path: string;
  body: string;
  author: string;
  timeline_start: number;
  timeline_end?: number | null;
  track_ids?: Array<string>;
  action_texts?: Array<string>;
  edit_decision_id?: string | null;
}

export interface CommentPatchRequest {
  path: string;
  body?: string | null;
  resolved?: boolean | null;
  by?: string | null;
  track_ids?: Array<string> | null;
  timeline_start?: number | null;
  timeline_end?: number | null;
}

export interface CommentReplyRequest {
  path: string;
  body: string;
  author: string;
}

export interface DawExportRequest {
  path: string;
  format: DawFormat;
}

export interface DawExportStarted {
  job_id: string;
  job: Record<string, unknown>;
}

export type DawFormat = "rpp" | "aaf" | "sesx";

export interface DelegatedSharingApprovalCreateRequest {
  path: string;
  action:
    | "create_review_share"
    | "pause_review_share"
    | "revoke_share"
    | "restore_share"
    | "create_record_room"
    | "replace_record_invite"
    | "revoke_record_room"
    | "launch_network_viewer";
  scope_key: string;
  actor_slug?: string | null;
  expires_at?: string | null;
}

export interface DelegatedSharingApprovalRevokeRequest {
  path: string;
}

export interface ExactRangeTarget {
  kind?: "exact_range";
  intervals: Array<RangeInterval>;
  track_ids: Array<string>;
  clips: Array<Clip>;
  media_seals: Record<string, string>;
}

export interface ExpectedTimingWord {
  text: string;
  start: number;
  end: number;
}

export interface ExportDeliverablesRequest {
  path: string;
  formats?: Array<Record<string, unknown>> | null;
  target?: ExportTarget | null;
  range?: ExportRange | null;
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

/** A timeline range in seconds. Whether it is finite and inside the timeline is the route's 400. */
export interface ExportRange {
  start_s: number;
  end_s: number;
  name?: string | null;
  overwrite?: boolean;
}

export interface ExportRevealRequest {
  path: string;
  id: string;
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

/** The shape of a clip edge's fade. Linear is the default and is left out of the file. */
export type FadeCurve = "linear" | "equal_power" | "s";

/** One edit to the episode's podcast listing; the empty string unsets. */
export interface FeedEditRequest {
  path: string;
  edit: SetEdit | UnsetEdit;
  by?: "person" | "agent" | "guest";
  expected?: FeedFieldBaseline | null;
}

/** What the listing showed when the edit began. */
export interface FeedFieldBaseline {
  /** The value set by hand, or null while it was automatic. */
  value?: string | number | boolean | Array<string> | null;
  /** Stands for value once the server has read it; leave it out. */
  digest?: string | null;
}

/** Write the episode's feed file. */
export interface FeedWriteRequest {
  path: string;
}

/** Re-check stored grounded show-note and clip-copy proposals against the transcript. */
export interface GroundedCopyCheckRequest {
  path: string;
  ids?: Array<string> | null;
}

/** Accept or reject pending grounded show-note or approved-clip copy proposals. */
export interface GroundedCopyDecideRequest {
  path: string;
  accept_ids?: Array<string>;
  reject_ids?: Array<string>;
  allow_ungrounded?: boolean;
}

/** Add a checked, waiting ``.sharecutkit`` upload to the library (a newer kit becomes the next version). */
export interface KitImportCommit {
  token: string;
}

/** One segment of a kit being saved from Studio, as the sheet sends it. */
export interface KitSaveEntry {
  segment_id: string;
  at: string | number;
  version?: number | null;
  note?: string | null;
}

/** Save a kit: a name and its entries in the order they apply. A kit touches no episode. */
export interface KitSaveRequest {
  name: string;
  entries: Array<KitSaveEntry>;
  expected_version?: number | null;
  expected_content_sha256?: string | null;
}

export interface ListenUndoRequest {
  path: string;
}

export interface ListenUpdateRequest {
  path: string;
  restorable?: boolean;
}

export interface NetworkViewerLaunchRequest {
  path: string;
  host?: string;
  port?: number;
  open_browser?: boolean;
  tls?: boolean;
}

export interface PipelineAnalyzeRequest {
  path: string;
  apply?: boolean;
}

export interface PipelineCancelRequest {
  job_id?: string | null;
}

export interface PipelineConfigPutRequest {
  path: string;
  config?: Record<string, unknown> | null;
  enabled_steps?: Array<string> | null;
  unattended?: boolean | null;
  reset?: boolean;
}

export interface PipelineRetryRequest {
  path: string;
  job_id: string;
}

export interface PipelineRunRequest {
  path: string;
  from_step?: string | null;
  only_step?: string | null;
  skip_steps?: Array<string> | null;
  enabled_steps?: Array<string> | null;
  unattended?: boolean | null;
  config?: Record<string, unknown> | null;
  use_working_set?: boolean;
  force_transcribe?: boolean;
  retime_words?: boolean;
  overwrite_edited?: boolean;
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

/** ``[start_s, end_s)`` in source seconds that the solver certified quiet. */
export interface QuietSpan {
  start_s: number;
  end_s: number;
}

export interface RangeInterval {
  start: number;
  end: number;
}

export interface RecordInviteDeliverRequest {
  path: string;
  role?: "guest" | "producer";
  public_base_url?: string | null;
  lan_host?: string | null;
  lan_port?: number;
  tls?: boolean;
  reuse_existing?: boolean;
  create_if_missing?: boolean;
  with_video?: boolean;
  expires_at?: string | null;
}

export interface RecordInviteReplaceRequest {
  path: string;
}

export interface RecordRoomCreateRequest {
  path: string;
  expires_at?: string | null;
  target?: Record<string, unknown> | null;
  land_first?: boolean;
  with_video?: boolean;
}

export interface RecordRoomRestoreRequest {
  path: string;
}

export interface RecordRoomRevokeRequest {
  path: string;
  restorable?: boolean;
}

export interface RenderPreviewRequest {
  path: string;
}

/** Review-link roles, as in Google Docs (communication philosophy § Terminology). */
export type ReviewRole = "viewer" | "commenter" | "editor";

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

/** Room tone tiled under a muted span: this stretch of ``source_id``'s audio. ``source_id`` names a ``sources[]`` entry (a recorded room-tone bed); ``None`` is air sampled from the track's own media. */
export interface RoomToneFill {
  start_s: number;
  end_s: number;
  source_id?: string | null;
}

/** Add a checked, waiting ``.sharecutseg`` upload to the library. */
export interface SegmentImportCommit {
  token: string;
}

/** Where a clip came from in the segment library, kept so a later slice can see drift. ``content_sha256`` is the stored version's ``SegmentFile.content_sha256`` at insert time. */
export interface SegmentRef {
  segment_id: string;
  version: number;
  content_sha256: string;
}

/** Save clips of an episode into the segment library as a copy. */
export interface SegmentSaveRequest {
  path: string;
  name: string;
  kind?: string | null;
  clip_ids?: Array<string> | null;
  time_range?: string | null;
  role?: TrackRole | null;
}

/** Typed command submit - agent, viewer, and CLI use the same shape. */
export interface SessionCommandRequest {
  client_id: string;
  client_seq: number;
  role?: string;
  type: string;
  payload?: Record<string, unknown>;
  command_id?: string | null;
  causation_id?: string | null;
  label?: string | null;
}

export interface SetEdit {
  op?: "set";
  key: string;
  value: string | number | boolean | Array<string>;
  link?: boolean;
}

export interface ShareCreateRequest {
  path: string;
  role?: ReviewRole;
  with_mcp?: boolean;
  mcp_profile?: string | null;
  review_version_id?: string | null;
  freeze?: boolean;
  listen?: boolean;
}

export interface ShareDeliverRequest {
  path: string;
  role?: ReviewRole;
  public_base_url?: string | null;
  lan_host?: string | null;
  lan_port?: number;
  tls?: boolean;
  with_mcp?: boolean;
  mcp_profile?: string | null;
  review_version_id?: string | null;
  pin?: boolean;
  existing_token?: string | null;
}

export interface SharePauseRequest {
  path: string;
  paused?: boolean;
}

export interface ShareRestoreRequest {
  path: string;
}

export interface ShareRestoreResponse {
  restored: boolean;
  token: string;
}

export interface ShareRevokeRequest {
  path: string;
  restorable?: boolean;
}

export interface ShareRevokeResponse {
  revoked: boolean;
  token: string;
  restorable_until?: string | null;
  restore_ms?: number | null;
}

/** ``[start_s, end_s)`` in source-media seconds. */
export interface SourceSpan {
  start_s: number;
  end_s: number;
}

/** Move a timeline range from one speaker-split lane to a sibling (``SpeakerService``). */
export interface SpeakerMoveLaneSpanRequest {
  path: string;
  from_lane: string;
  to_lane: string;
  timeline_start: number;
  timeline_end: number;
}

/** Studio's Split speakers: the count is the host's, never guessed (``SpeakerService``). */
export interface SpeakerSplitRequest {
  path: string;
  track_id: string;
  speaker_count: number;
  names?: Array<string> | null;
  dry_run?: boolean;
  enrollment?: Record<string, Array<[number, number]>> | null;
}

export interface TimingStep {
  at: number;
  delta_sec: number;
  quiet?: QuietSpan | null;
}

export type TrackRole = "dialogue" | "music" | "sfx" | "intro" | "outro";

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

export interface TranscriptExportRequest {
  path: string;
  formats?: Array<string>;
  dry_run?: boolean;
  with_text?: boolean;
}

export interface TranscriptGlossaryTextRequest {
  path: string;
  heard: string;
  corrected: string;
}

export interface TranscriptRefineDoneRequest {
  path: string;
  notes?: string | null;
  expected_fingerprint?: string | null;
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

export interface TranscriptRefineWaiveRequest {
  path: string;
  reason: string;
}

export interface TranscriptReplacementPreviewRequest {
  search: string;
  replacement: string;
  match_case?: boolean;
  path: string;
}

export interface TranscriptVocabularyPutRequest {
  path: string;
  terms: Array<string>;
  guest_names: Array<string>;
  base_revision: string | null;
}

export interface TranscriptWordTimingContextRequest {
  path: string;
  target: WordTimingTargetPayload;
  expected_word: ExpectedTimingWord;
}

export interface UnsetEdit {
  op?: "unset";
  key: string;
}

/** Partial DAW transport snapshot (compat POST → typed commands). */
export interface ViewerSessionSnapshot {
  playhead_sec?: number | null;
  is_playing?: boolean | null;
  audition_mode?: string | null;
  region?: Record<string, unknown> | null;
  source?: string | null;
  track_id?: string | null;
  query?: string | null;
  match_index?: number | null;
  selection?: Record<string, unknown> | null;
  viewer_mute?: Record<string, boolean> | null;
  solo_tracks?: Record<string, boolean> | null;
  tier?: string | null;
  dry_run?: boolean | null;
  wav?: string | null;
  compare_segments?: Array<Record<string, unknown>> | null;
  ack_command_id?: string | null;
  client_id?: string | null;
  label?: string | null;
}

export interface WordTimingTargetPayload {
  track_id: string;
  source_id: string | null;
  word_index: number;
  /** Last word of a run (inclusive): moves only its first start and last end. */
  end_word_index?: number | null;
}
