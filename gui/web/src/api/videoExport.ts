import type {
  EncoderCandidateResponse,
  ExportChunkSpecResponse,
  FrameRateResponse,
  IncrementalChunkEntryResponse,
  IncrementalRenderPlanResponse,
  ProjectChunkExportPlanResponse,
  SocialClipExportPlanResponse,
  SocialClipSidecarResponse,
  SocialVideoClipPlanResponse,
  VideoExportReadinessResponse,
  VideoHandoffExportResponse,
} from "../types/api.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { apiFetch } from "./http";

export type {
  EncoderCandidateResponse,
  ExportChunkSpecResponse,
  FrameRateResponse,
  IncrementalChunkEntryResponse,
  IncrementalRenderPlanResponse,
  ProjectChunkExportPlanResponse,
  SocialClipExportPlanResponse,
  SocialClipSidecarResponse,
  SocialVideoClipPlanResponse,
  VideoExportReadinessResponse,
  VideoHandoffExportResponse,
} from "../types/api.generated";

/** What a finished program render reports as its job's `result`. */
export type VideoExportRenderResponse = {
  readonly preset_id: VideoPresetId;
  readonly output_relpath: string;
  readonly total_chunks: number;
  readonly cache_hits: number;
  readonly chunks_rendered: number;
  readonly encoder_tier: VideoEncoderTier;
  readonly encoder_used: string;
  readonly plan_digest: string;
  readonly bytes_written: number;
  readonly duration_sec: number;
  readonly master_audio_muxed: boolean;
};

/** What a finished social clip render reports as its job's `result`. */
export type SocialVideoClipRenderResponse = {
  readonly clip_id: string;
  readonly preset_id: VideoPresetId;
  readonly video_relpath: string;
  readonly sidecar_relpath?: string | null;
  readonly captions_burned_in: boolean;
  readonly encoder_used: string;
  readonly plan_digest: string;
  readonly bytes_written: number;
  readonly duration_sec: number;
  readonly master_audio_muxed: boolean;
};

export type VideoPresetId = ProjectChunkExportPlanResponse["preset_id"];
export type VideoHandoffFormat = VideoHandoffExportResponse["format"];
export type VideoDeliverReadinessStatus = NonNullable<
  VideoExportReadinessResponse["status"]
>;
export type VideoEncoderTier = NonNullable<
  VideoExportReadinessResponse["encoder_tier"]
>;

export type FetchVideoExportReadinessOptions = {
  readonly projectPath: string;
  readonly presetId?: VideoPresetId;
  readonly signal?: AbortSignal;
};

export type ExportVideoHandoffOptions = {
  readonly projectPath: string;
  readonly fmt?: VideoHandoffFormat;
  readonly outputPath?: string | null;
  readonly masterAudioPath?: string | null;
  readonly signal?: AbortSignal;
};

export type PlanVideoExportOptions = {
  readonly projectPath: string;
  readonly presetId?: VideoPresetId;
  readonly cachedChunkHashes?:
    | Readonly<Record<string, string>>
    | readonly string[]
    | null;
  readonly allowHevcHardware?: boolean;
  readonly signal?: AbortSignal;
};

export type PlanVideoSocialClipOptions = {
  readonly projectPath: string;
  readonly clipId: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly presetId?: VideoPresetId;
  readonly writeSidecar?: boolean;
  readonly signal?: AbortSignal;
};

export type RenderVideoExportOptions = {
  readonly projectPath: string;
  readonly presetId?: VideoPresetId;
  readonly outputPath?: string | null;
  readonly masterAudioPath?: string | null;
  readonly cacheDirRel?: string | null;
  readonly allowHevcHardware?: boolean;
  readonly requireMasterAudio?: boolean;
  readonly signal?: AbortSignal;
};

export type RenderVideoSocialClipOptions = {
  readonly projectPath: string;
  readonly clipId: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly presetId?: VideoPresetId;
  readonly burnCaptions?: boolean;
  readonly highlightActiveWord?: boolean;
  readonly writeSidecar?: boolean;
  readonly requireMasterAudio?: boolean;
  readonly allowHevcHardware?: boolean;
  readonly masterAudioPath?: string | null;
  readonly signal?: AbortSignal;
};

const READINESS_PATH = "/api/video/export/readiness";
const HANDOFF_PATH = "/api/video/export/handoff";
const PLAN_PATH = "/api/video/export/plan";
const RENDER_PATH = "/api/video/export/render";
const SOCIAL_CLIP_PATH = "/api/video/export/social-clip";
const SOCIAL_CLIP_RENDER_PATH = "/api/video/export/social-clip/render";

const PRESET_IDS = new Set<string>([
  "youtube_4k",
  "youtube_1080p",
  "social_vertical",
  "social_square",
  "social_portrait",
]);
const HANDOFF_FORMATS = new Set<string>(["otio", "fcpxml"]);
const READINESS_STATUSES = new Set<string>(["ready", "blocked", "warning"]);
const ENCODER_TIERS = new Set<string>(["hw", "openh264", "none"]);
const ACTIVE_ENCODER_TIERS = new Set<string>(["hw", "openh264"]);
const CODECS = new Set<string>(["h264", "hevc"]);
const ASPECTS = new Set<string>(["16:9", "9:16", "1:1", "4:5"]);
const CAPTIONS_FORMATS = new Set<string>(["none", "burned_in", "srt", "vtt"]);

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireNonEmpty(value: string, label: string): string {
  const clean = value.trim();
  if (!clean) {
    throw new Error(`A valid ${label} is required.`);
  }
  return clean;
}

function requirePresetId(presetId: string): VideoPresetId {
  if (!PRESET_IDS.has(presetId)) {
    throw new Error(`Unsupported video export preset: ${presetId}`);
  }
  return presetId as VideoPresetId;
}

function requireHandoffFormat(fmt: string): VideoHandoffFormat {
  if (!HANDOFF_FORMATS.has(fmt)) {
    throw new Error(`Unsupported handoff format: ${fmt}`);
  }
  return fmt as VideoHandoffFormat;
}

function withProjectPath(base: string, projectPath: string): string {
  const clean = requireProjectPath(projectPath);
  return `${base}?path=${encodeURIComponent(clean)}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNum(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isStringArray(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((entry) => typeof entry === "string")
  );
}

function isValidFrameRate(value: unknown): value is FrameRateResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.num) &&
    isFiniteNum(value.den) &&
    value.den > 0 &&
    isFiniteNum(value.fps) &&
    value.fps > 0
  );
}

function isValidEncoderCandidate(
  value: unknown,
): value is EncoderCandidateResponse {
  return (
    isRecord(value) &&
    typeof value.tier === "string" &&
    ACTIVE_ENCODER_TIERS.has(value.tier) &&
    typeof value.codec === "string" &&
    CODECS.has(value.codec) &&
    typeof value.encoder_name === "string" &&
    (value.max_pixels === undefined ||
      value.max_pixels === null ||
      isFiniteNum(value.max_pixels))
  );
}

function isValidIncrementalChunkEntry(
  value: unknown,
): value is IncrementalChunkEntryResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.index) &&
    isFiniteNum(value.start_sec) &&
    isFiniteNum(value.end_sec) &&
    isFiniteNum(value.frame_count) &&
    typeof value.chunk_hash === "string" &&
    typeof value.cache_hit === "boolean" &&
    typeof value.artifact_relpath === "string"
  );
}

function isValidExportChunkSpec(
  value: unknown,
): value is ExportChunkSpecResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.index) &&
    isFiniteNum(value.start_sec) &&
    isFiniteNum(value.end_sec) &&
    isFiniteNum(value.frame_count) &&
    Array.isArray(value.shot_spans) &&
    Array.isArray(value.overlays) &&
    typeof value.captions_digest === "string" &&
    typeof value.preset_id === "string" &&
    PRESET_IDS.has(value.preset_id) &&
    isFiniteNum(value.width) &&
    isFiniteNum(value.height) &&
    isValidFrameRate(value.fps)
  );
}

function isValidRenderPlan(
  value: unknown,
): value is IncrementalRenderPlanResponse {
  return (
    isRecord(value) &&
    typeof value.preset_id === "string" &&
    PRESET_IDS.has(value.preset_id) &&
    isValidEncoderCandidate(value.encoder) &&
    Array.isArray(value.entries) &&
    value.entries.every(isValidIncrementalChunkEntry) &&
    Array.isArray(value.cache_hits) &&
    value.cache_hits.every(isValidIncrementalChunkEntry) &&
    Array.isArray(value.chunks_to_render) &&
    value.chunks_to_render.every(isValidIncrementalChunkEntry)
  );
}

function isValidSocialSidecar(
  value: unknown,
): value is SocialClipSidecarResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.schema_version) &&
    typeof value.clip_id === "string" &&
    typeof value.video_relpath === "string" &&
    typeof value.preset_id === "string" &&
    PRESET_IDS.has(value.preset_id) &&
    typeof value.aspect === "string" &&
    ASPECTS.has(value.aspect) &&
    isFiniteNum(value.width) &&
    isFiniteNum(value.height) &&
    isFiniteNum(value.duration_sec) &&
    typeof value.master_audio_sha256 === "string" &&
    typeof value.subplan_hash === "string" &&
    isValidEncoderCandidate(value.encoder) &&
    typeof value.captions_format === "string" &&
    CAPTIONS_FORMATS.has(value.captions_format)
  );
}

function isValidSocialExportPlan(
  value: unknown,
): value is SocialClipExportPlanResponse {
  return (
    isRecord(value) &&
    typeof value.clip_id === "string" &&
    typeof value.video_relpath === "string" &&
    typeof value.sidecar_relpath === "string" &&
    isValidSocialSidecar(value.sidecar)
  );
}

function parseReadinessResponse(body: unknown): VideoExportReadinessResponse {
  if (!isRecord(body) || typeof body.visible !== "boolean") {
    throw new Error("Invalid video export readiness payload.");
  }
  const optionalBad =
    (body.preset_id !== undefined &&
      (typeof body.preset_id !== "string" ||
        !PRESET_IDS.has(body.preset_id))) ||
    (body.status !== undefined &&
      (typeof body.status !== "string" ||
        !READINESS_STATUSES.has(body.status))) ||
    (body.blockers !== undefined && !isStringArray(body.blockers)) ||
    (body.warnings !== undefined && !isStringArray(body.warnings)) ||
    (body.master_audio_present !== undefined &&
      typeof body.master_audio_present !== "boolean") ||
    (body.unsynced_cameras !== undefined &&
      !isFiniteNum(body.unsynced_cameras)) ||
    (body.missing_media_count !== undefined &&
      !isFiniteNum(body.missing_media_count)) ||
    (body.estimated_output_bytes !== undefined &&
      !isFiniteNum(body.estimated_output_bytes)) ||
    (body.required_disk_bytes !== undefined &&
      !isFiniteNum(body.required_disk_bytes)) ||
    (body.available_disk_bytes !== undefined &&
      !isFiniteNum(body.available_disk_bytes)) ||
    (body.encoder_tier !== undefined &&
      (typeof body.encoder_tier !== "string" ||
        !ENCODER_TIERS.has(body.encoder_tier))) ||
    (body.encoder_name !== undefined &&
      body.encoder_name !== null &&
      typeof body.encoder_name !== "string") ||
    (body.text_blocker !== undefined &&
      body.text_blocker !== null &&
      typeof body.text_blocker !== "string") ||
    (body.duration_sec !== undefined && !isFiniteNum(body.duration_sec));
  if (optionalBad) {
    throw new Error("Invalid video export readiness payload.");
  }
  if (!body.visible) {
    return {
      visible: false,
      preset_id:
        (body.preset_id as VideoPresetId | undefined) ?? "youtube_1080p",
      status:
        (body.status as VideoDeliverReadinessStatus | undefined) ?? "blocked",
      blockers: (body.blockers as string[] | undefined) ?? [],
      warnings: (body.warnings as string[] | undefined) ?? [],
      master_audio_present:
        (body.master_audio_present as boolean | undefined) ?? false,
      unsynced_cameras: (body.unsynced_cameras as number | undefined) ?? 0,
      missing_media_count:
        (body.missing_media_count as number | undefined) ?? 0,
      estimated_output_bytes:
        (body.estimated_output_bytes as number | undefined) ?? 0,
      required_disk_bytes:
        (body.required_disk_bytes as number | undefined) ?? 0,
      available_disk_bytes:
        (body.available_disk_bytes as number | undefined) ?? 0,
      encoder_tier:
        (body.encoder_tier as VideoEncoderTier | undefined) ?? "none",
      encoder_name: (body.encoder_name as string | null | undefined) ?? null,
      duration_sec: (body.duration_sec as number | undefined) ?? 0,
    };
  }
  if (
    body.preset_id === undefined ||
    body.status === undefined ||
    body.blockers === undefined ||
    body.warnings === undefined ||
    body.master_audio_present === undefined ||
    body.unsynced_cameras === undefined ||
    body.missing_media_count === undefined ||
    body.estimated_output_bytes === undefined ||
    body.required_disk_bytes === undefined ||
    body.available_disk_bytes === undefined ||
    body.encoder_tier === undefined ||
    body.duration_sec === undefined
  ) {
    throw new Error("Invalid video export readiness payload.");
  }
  return body as VideoExportReadinessResponse;
}

function parseHandoffResponse(body: unknown): VideoHandoffExportResponse {
  if (
    !isRecord(body) ||
    typeof body.format !== "string" ||
    !HANDOFF_FORMATS.has(body.format) ||
    typeof body.output_relpath !== "string" ||
    typeof body.handoff_digest !== "string" ||
    !isFiniteNum(body.bytes_written) ||
    !isFiniteNum(body.video_clip_count) ||
    !isFiniteNum(body.audio_clip_count) ||
    !isFiniteNum(body.marker_count) ||
    !isFiniteNum(body.duration_sec)
  ) {
    throw new Error("Invalid video handoff export payload.");
  }
  return body as unknown as VideoHandoffExportResponse;
}

function parseChunkExportPlanResponse(
  body: unknown,
): ProjectChunkExportPlanResponse {
  if (
    !isRecord(body) ||
    typeof body.preset_id !== "string" ||
    !PRESET_IDS.has(body.preset_id) ||
    !isFiniteNum(body.width) ||
    !isFiniteNum(body.height) ||
    !isValidFrameRate(body.fps) ||
    !isFiniteNum(body.duration_sec) ||
    !Array.isArray(body.encoder_ladder) ||
    !body.encoder_ladder.every(isValidEncoderCandidate) ||
    !isValidEncoderCandidate(body.active_encoder) ||
    !Array.isArray(body.chunks) ||
    !body.chunks.every(isValidExportChunkSpec) ||
    !isValidRenderPlan(body.render_plan) ||
    !isFiniteNum(body.total_chunks) ||
    !isFiniteNum(body.cached_chunks) ||
    !isFiniteNum(body.chunks_to_render)
  ) {
    throw new Error("Invalid video export plan payload.");
  }
  return body as unknown as ProjectChunkExportPlanResponse;
}

function parseSocialClipPlanResponse(
  body: unknown,
): SocialVideoClipPlanResponse {
  if (
    !isRecord(body) ||
    typeof body.clip_id !== "string" ||
    typeof body.preset_id !== "string" ||
    !PRESET_IDS.has(body.preset_id) ||
    !isFiniteNum(body.start_sec) ||
    !isFiniteNum(body.end_sec) ||
    !isFiniteNum(body.duration_sec) ||
    typeof body.video_relpath !== "string" ||
    typeof body.sidecar_relpath !== "string" ||
    typeof body.sidecar_written !== "boolean" ||
    !isValidSocialExportPlan(body.plan)
  ) {
    throw new Error("Invalid social video clip plan payload.");
  }
  return body as unknown as SocialVideoClipPlanResponse;
}

export function parseVideoRenderResponse(
  body: unknown,
): VideoExportRenderResponse {
  if (
    !isRecord(body) ||
    typeof body.preset_id !== "string" ||
    !PRESET_IDS.has(body.preset_id) ||
    typeof body.output_relpath !== "string" ||
    !isFiniteNum(body.total_chunks) ||
    !isFiniteNum(body.cache_hits) ||
    !isFiniteNum(body.chunks_rendered) ||
    typeof body.encoder_tier !== "string" ||
    !ENCODER_TIERS.has(body.encoder_tier) ||
    typeof body.encoder_used !== "string" ||
    typeof body.plan_digest !== "string" ||
    !isFiniteNum(body.bytes_written) ||
    !isFiniteNum(body.duration_sec) ||
    typeof body.master_audio_muxed !== "boolean"
  ) {
    throw new Error("Invalid video export render payload.");
  }
  return body as unknown as VideoExportRenderResponse;
}

export function parseStartedJob(
  body: unknown,
  kind: PipelineJobSnapshot["kind"] = "video_export",
): PipelineJobSnapshot {
  const job = isRecord(body) ? body.job : null;
  if (!isRecord(job) || typeof job.id !== "string" || job.kind !== kind) {
    throw new Error(
      kind === "video_export"
        ? "Could not track the video export."
        : "Could not track the copy.",
    );
  }
  return job as unknown as PipelineJobSnapshot;
}

export function parseSocialClipRenderResponse(
  body: unknown,
): SocialVideoClipRenderResponse {
  if (
    !isRecord(body) ||
    typeof body.clip_id !== "string" ||
    typeof body.preset_id !== "string" ||
    !PRESET_IDS.has(body.preset_id) ||
    typeof body.video_relpath !== "string" ||
    (body.sidecar_relpath !== undefined &&
      body.sidecar_relpath !== null &&
      typeof body.sidecar_relpath !== "string") ||
    typeof body.captions_burned_in !== "boolean" ||
    typeof body.encoder_used !== "string" ||
    typeof body.plan_digest !== "string" ||
    !isFiniteNum(body.bytes_written) ||
    !isFiniteNum(body.duration_sec) ||
    typeof body.master_audio_muxed !== "boolean"
  ) {
    throw new Error("Invalid social video clip render payload.");
  }
  return body as unknown as SocialVideoClipRenderResponse;
}

function validateSocialClipArgs(options: {
  readonly clipId: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly presetId?: VideoPresetId;
}): { readonly clipId: string; readonly presetId: VideoPresetId } {
  const clipId = requireNonEmpty(options.clipId, "social clip ID");
  const presetId = requirePresetId(options.presetId ?? "social_vertical");
  if (!Number.isFinite(options.startSec) || options.startSec < 0) {
    throw new Error("Social clip start time must be zero or greater.");
  }
  if (!Number.isFinite(options.endSec) || options.endSec <= options.startSec) {
    throw new Error("Social clip end time must be after start time.");
  }
  return { clipId, presetId };
}

/**
 * Fetch host-only video export readiness checks for a project and preset.
 */
export async function fetchVideoExportReadiness(
  options: FetchVideoExportReadinessOptions,
): Promise<VideoExportReadinessResponse> {
  const presetId = requirePresetId(options.presetId ?? "youtube_1080p");
  const url = `${withProjectPath(READINESS_PATH, options.projectPath)}&preset_id=${encodeURIComponent(presetId)}`;
  const res = await apiFetch(
    options.projectPath,
    { host: url },
    { signal: options.signal },
  );
  const body: unknown = await res.json();
  return parseReadinessResponse(body);
}

/**
 * Export an NLE handoff timeline (`.otio` or `.fcpxml`) for a host project.
 */
export async function exportVideoHandoff(
  options: ExportVideoHandoffOptions,
): Promise<VideoHandoffExportResponse> {
  const fmt = requireHandoffFormat(options.fmt ?? "otio");
  const payload: {
    fmt: VideoHandoffFormat;
    output_path?: string;
    master_audio_path?: string;
  } = { fmt };
  const cleanOutputPath = options.outputPath?.trim();
  if (cleanOutputPath) {
    payload.output_path = cleanOutputPath;
  }
  const cleanMasterAudio = options.masterAudioPath?.trim();
  if (cleanMasterAudio) {
    payload.master_audio_path = cleanMasterAudio;
  }
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(HANDOFF_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseHandoffResponse(body);
}

/**
 * Build an incremental chunked video export plan for the active episode.
 */
export async function planVideoExport(
  options: PlanVideoExportOptions,
): Promise<ProjectChunkExportPlanResponse> {
  const presetId = requirePresetId(options.presetId ?? "youtube_1080p");
  const payload: {
    preset_id: VideoPresetId;
    allow_hevc_hardware: boolean;
    cached_chunk_hashes?: Readonly<Record<string, string>> | readonly string[];
  } = {
    preset_id: presetId,
    allow_hevc_hardware: options.allowHevcHardware === true,
  };
  if (
    options.cachedChunkHashes !== undefined &&
    options.cachedChunkHashes !== null
  ) {
    payload.cached_chunk_hashes = options.cachedChunkHashes;
  }
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(PLAN_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseChunkExportPlanResponse(body);
}

/**
 * Plan a cropped social video clip span (`endSec > startSec`) with optional sidecar write.
 */
export async function planVideoSocialClip(
  options: PlanVideoSocialClipOptions,
): Promise<SocialVideoClipPlanResponse> {
  const { clipId, presetId } = validateSocialClipArgs(options);
  const payload = {
    clip_id: clipId,
    start_sec: options.startSec,
    end_sec: options.endSec,
    preset_id: presetId,
    write_sidecar: options.writeSidecar === true,
  };
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(SOCIAL_CLIP_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseSocialClipPlanResponse(body);
}

/**
 * Execute host-only chunked FFmpeg video render (`POST /api/video/export/render`).
 */
export async function startVideoExport(
  options: RenderVideoExportOptions,
): Promise<PipelineJobSnapshot> {
  const presetId = requirePresetId(options.presetId ?? "youtube_1080p");
  const payload: Record<string, unknown> = {
    preset_id: presetId,
    allow_hevc_hardware: options.allowHevcHardware === true,
    require_master_audio: options.requireMasterAudio ?? true,
  };
  const cleanOutput = options.outputPath?.trim();
  if (cleanOutput) {
    payload.output_path = cleanOutput;
  }
  const cleanMasterAudio = options.masterAudioPath?.trim();
  if (cleanMasterAudio) {
    payload.master_audio_path = cleanMasterAudio;
  }
  const cleanCacheDir = options.cacheDirRel?.trim();
  if (cleanCacheDir) {
    payload.cache_dir_rel = cleanCacheDir;
  }
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(RENDER_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseStartedJob(body);
}

/**
 * Render a social video clip MP4 (`POST /api/video/export/social-clip/render`).
 */
export async function startVideoSocialClip(
  options: RenderVideoSocialClipOptions,
): Promise<PipelineJobSnapshot> {
  const { clipId, presetId } = validateSocialClipArgs(options);
  const payload: Record<string, unknown> = {
    clip_id: clipId,
    start_sec: options.startSec,
    end_sec: options.endSec,
    preset_id: presetId,
    burn_captions: options.burnCaptions === true,
    highlight_active_word: options.highlightActiveWord === true,
    write_sidecar: options.writeSidecar ?? true,
    require_master_audio: options.requireMasterAudio ?? true,
    allow_hevc_hardware: options.allowHevcHardware === true,
  };
  const cleanMasterAudio = options.masterAudioPath?.trim();
  if (cleanMasterAudio) {
    payload.master_audio_path = cleanMasterAudio;
  }
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(SOCIAL_CLIP_RENDER_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseStartedJob(body);
}
