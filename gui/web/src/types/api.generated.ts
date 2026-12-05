/** Generated from FastAPI OpenAPI schema by scripts/export_api_types.py — do not edit by hand. Run `make schema-export`. */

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

export interface ClipGeometry {
  id: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
  source_id: string | null;
}

export interface DawExportStarted {
  job_id: string;
  job: Record<string, unknown>;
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

export type FailureKind =
  | "network"
  | "timeout"
  | "relay closed"
  | "rate limited"
  | "auth"
  | "unavailable"
  | "config"
  | "error";

export interface HostMcpActivityResponse {
  mounted: boolean;
  last_request_at: string | null;
  age_seconds: number | null;
}

export interface KitOffer {
  offer: boolean;
  reason: string;
  kits: Array<OfferKit>;
  unusable: Array<UnusableKit>;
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

export interface UnusableKit {
  id: string;
  name: string;
  version: number;
  missing: number;
  problem: string;
}

/** Typed 2xx JSON responses keyed by FastAPI ``METHOD /path``. */
export interface ApiRouteResponses {
  readonly "GET /api/host-mcp/activity": HostMcpActivityResponse;
  readonly "GET /api/kits/offer": KitOffer;
  readonly "GET /api/review/{token}/daw/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/speaker/doctor": SpeakerDoctorResponse;
  readonly "GET /api/transcript/refine/status": TranscriptRefineStatusView;
  readonly "GET /api/tunnel/status": TunnelStatusResponse;
  readonly "POST /api/boundary/audition": BoundaryAudition;
  readonly "POST /api/boundary/context": BoundaryContext;
  readonly "POST /api/export/daw": DawExportStarted;
  readonly "POST /api/export/deliverables/settings":
    | ExportSettingsAvailable
    | ExportSettingsUnavailable;
  readonly "POST /api/review/{token}/daw/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/review/{token}/daw/transcript/refine/waive": TranscriptRefineStatusView;
  readonly "POST /api/shares/rooms/{session_id}/restore": RoomRestoreResponse;
  readonly "POST /api/shares/rooms/{session_id}/revoke": RoomRevokeResponse;
  readonly "POST /api/shares/{share_token}/restore": ShareRestoreResponse;
  readonly "POST /api/shares/{share_token}/revoke": ShareRevokeResponse;
  readonly "POST /api/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;
  readonly "POST /api/speaker/split": SpeakerSplitResponse;
  readonly "POST /api/transcript/refine/done": TranscriptRefineStatusView;
  readonly "POST /api/transcript/refine/reopen": TranscriptRefineStatusView;
}
