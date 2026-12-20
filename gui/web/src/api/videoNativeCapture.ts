import type {
  BackgroundUploadStepResponse,
  IdleTimerDecisionResponse,
  IosPrivacyAuditResponse,
  NativeCaptureBackendResponse,
  NativeCaptureSessionDecisionResponse,
  ThermalPolicyDecisionResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  BackgroundUploadStepResponse,
  IdleTimerDecisionResponse,
  IosPrivacyAuditResponse,
  NativeCaptureBackendResponse,
  NativeCaptureSessionDecisionResponse,
  ThermalPolicyDecisionResponse,
} from "../types/api.generated";

export type NativeHostFamily = NonNullable<
  NativeCaptureBackendResponse["host_family"]
>;
export type NativeCaptureBackendKind = NonNullable<
  NativeCaptureBackendResponse["backend"]
>;
export type NativeCaptureRung = ThermalPolicyDecisionResponse["current_rung"];
export type NativeThermalState = ThermalPolicyDecisionResponse["thermal_state"];
export type ThermalNoticeCode = ThermalPolicyDecisionResponse["notice_code"];
export type BackgroundUploadAction = BackgroundUploadStepResponse["action"];

export type NativeCaptureBackendSnapshot = {
  readonly visible: boolean;
  readonly platform_name: string;
  readonly host_family: NativeHostFamily | null;
  readonly backend: NativeCaptureBackendKind | null;
  readonly container_format: string;
  readonly fragment_duration_sec: number;
  readonly supports_background_urlsession: boolean;
  readonly supports_idle_timer: boolean;
  readonly requires_thermal_monitoring: boolean;
  readonly required_privacy_keys: readonly string[];
};

export type FetchNativeCaptureBackendOptions = {
  readonly projectPath: string;
  readonly hostFamily?: NativeHostFamily | null;
  readonly signal?: AbortSignal;
};

export type EvaluateNativeCaptureSessionOptions = {
  readonly projectPath: string;
  readonly participantId: string;
  readonly currentRung: NativeCaptureRung;
  readonly thermalState?: NativeThermalState;
  readonly audioActive?: boolean;
  readonly appInForeground?: boolean;
  readonly isCapturingVideo?: boolean;
  readonly isFinalizingFlush?: boolean;
  readonly remainingPartNumbers?: readonly number[];
  readonly presignedAtSec?: number;
  readonly nowSec?: number;
  readonly presignTtlSec?: number;
  readonly refreshLeadSec?: number;
  readonly networkAvailable?: boolean;
  readonly lowPowerMode?: boolean;
  readonly allowsCellular?: boolean;
  readonly isCellular?: boolean;
  readonly signal?: AbortSignal;
};

export type AuditIosPrivacyManifestOptions = {
  readonly projectPath: string;
  readonly infoPlistPath?: string | null;
  readonly privacyManifestPath?: string | null;
  readonly infoPlist?: Readonly<Record<string, unknown>> | null;
  readonly privacyManifest?: Readonly<Record<string, unknown>> | null;
  readonly requiredInfoKeys?: readonly string[] | null;
  readonly requiredCategories?: readonly string[] | null;
  readonly signal?: AbortSignal;
};

const BACKEND_PATH = "/api/video/native-capture/backend";
const SESSION_EVALUATE_PATH = "/api/video/native-capture/session/evaluate";
const IOS_PRIVACY_AUDIT_PATH = "/api/video/native-capture/ios-privacy/audit";

const DEFAULT_PRESIGN_TTL_SEC = 7200;
const DEFAULT_PRESIGN_REFRESH_LEAD_SEC = 900;
const MAX_MULTIPART_PARTS = 10_000;

const HOST_FAMILIES = new Set<string>(["ios", "macos", "windows", "linux"]);
const BACKEND_KINDS = new Set<string>([
  "avfoundation_cmaf",
  "media_foundation_sink",
  "ffmpeg_v4l2",
]);
const CAPTURE_RUNGS = new Set<string>([
  "4k30",
  "1080p60",
  "1080p30",
  "720p30",
  "360p30",
  "audio-only",
]);
const THERMAL_STATES = new Set<string>([
  "nominal",
  "fair",
  "serious",
  "critical",
]);
const THERMAL_NOTICES = new Set<string>([
  "thermal_ok",
  "thermal_serious_stepped_down",
  "thermal_serious_floor",
  "thermal_critical_video_stopped_audio_kept",
]);
const BACKGROUND_ACTIONS = new Set<string>([
  "upload_next_part",
  "refresh_presign_urls",
  "wait_for_network",
  "wait_for_unmetered_network",
  "complete_multipart",
]);
const PRIVACY_SUFFIXES = new Set<string>([".json", ".plist", ".xcprivacy"]);

function hasControlChars(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      return true;
    }
  }
  return false;
}

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireCleanIdentifier(value: string, label: string): string {
  const trimmed = value.trim();
  if (
    !trimmed ||
    trimmed !== value ||
    hasControlChars(value) ||
    value.includes("/") ||
    value.includes("\\") ||
    value.includes("..") ||
    value.toLowerCase().startsWith("file:")
  ) {
    throw new Error(
      `${label} must be a clean identifier without controls or paths.`,
    );
  }
  return trimmed;
}

function requireCleanIdentifierSeq(
  values: readonly string[],
  label: string,
): readonly string[] {
  if (values.length === 0) {
    throw new Error(`${label} must contain at least one entry.`);
  }
  const seen = new Set<string>();
  const cleaned: string[] = [];
  for (const entry of values) {
    const clean = requireCleanIdentifier(entry, `${label} entry`);
    if (seen.has(clean)) {
      throw new Error(`${label} contains duplicate entry ${clean}.`);
    }
    seen.add(clean);
    cleaned.push(clean);
  }
  return cleaned;
}

function requireContainedManifestPath(value: string, label: string): string {
  const clean = value.trim();
  if (
    !clean ||
    hasControlChars(clean) ||
    clean.startsWith("/") ||
    clean.startsWith("\\") ||
    clean.includes("\\") ||
    clean.toLowerCase().startsWith("file:") ||
    clean.split("/").includes("..")
  ) {
    throw new Error(`${label} must be a workspace-relative path.`);
  }
  const dotIdx = clean.lastIndexOf(".");
  const suffix = dotIdx >= 0 ? clean.slice(dotIdx).toLowerCase() : "";
  if (!PRIVACY_SUFFIXES.has(suffix)) {
    throw new Error(`${label} must be a .json, .plist, or .xcprivacy file.`);
  }
  return clean;
}

function requireFiniteNonNeg(value: number, label: string): number {
  if (!Number.isFinite(value) || value < 0) {
    throw new Error(`${label} must be zero or a positive finite number.`);
  }
  return value;
}

function requireIntMin(value: number, min: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < min) {
    throw new Error(`${label} must be a whole number >= ${min}.`);
  }
  return value;
}

function withProjectPath(
  base: string,
  cleanPath: string,
  extra?: Readonly<Record<string, string>>,
): string {
  const params = new URLSearchParams();
  if (extra) {
    for (const [key, value] of Object.entries(extra)) {
      params.set(key, value);
    }
  }
  params.set("path", cleanPath);
  return `${base}?${params.toString()}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNonNeg(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isNullableString(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === "string";
}

function isStringArray(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function parseBackendResponse(body: unknown): NativeCaptureBackendSnapshot {
  if (!isRecord(body) || typeof body.visible !== "boolean") {
    throw new Error("The native capture backend response was unreadable.");
  }
  if (body.visible === false) {
    if (
      (body.host_family !== undefined &&
        body.host_family !== null &&
        (typeof body.host_family !== "string" ||
          !HOST_FAMILIES.has(body.host_family))) ||
      (body.backend !== undefined &&
        body.backend !== null &&
        (typeof body.backend !== "string" || !BACKEND_KINDS.has(body.backend)))
    ) {
      throw new Error("The native capture backend response was unreadable.");
    }
    return {
      visible: false,
      platform_name: "",
      host_family: null,
      backend: null,
      container_format: "",
      fragment_duration_sec: 0,
      supports_background_urlsession: false,
      supports_idle_timer: false,
      requires_thermal_monitoring: false,
      required_privacy_keys: [],
    };
  }
  if (
    typeof body.platform_name !== "string" ||
    typeof body.host_family !== "string" ||
    !HOST_FAMILIES.has(body.host_family) ||
    typeof body.backend !== "string" ||
    !BACKEND_KINDS.has(body.backend) ||
    typeof body.container_format !== "string" ||
    !isFiniteNonNeg(body.fragment_duration_sec) ||
    typeof body.supports_background_urlsession !== "boolean" ||
    typeof body.supports_idle_timer !== "boolean" ||
    typeof body.requires_thermal_monitoring !== "boolean" ||
    !isStringArray(body.required_privacy_keys)
  ) {
    throw new Error("The native capture backend response was unreadable.");
  }
  return {
    visible: true,
    platform_name: body.platform_name,
    host_family: body.host_family as NativeHostFamily,
    backend: body.backend as NativeCaptureBackendKind,
    container_format: body.container_format,
    fragment_duration_sec: body.fragment_duration_sec,
    supports_background_urlsession: body.supports_background_urlsession,
    supports_idle_timer: body.supports_idle_timer,
    requires_thermal_monitoring: body.requires_thermal_monitoring,
    required_privacy_keys: body.required_privacy_keys,
  };
}

function isValidThermalDecision(
  value: unknown,
): value is ThermalPolicyDecisionResponse {
  return (
    isRecord(value) &&
    typeof value.current_rung === "string" &&
    CAPTURE_RUNGS.has(value.current_rung) &&
    typeof value.target_rung === "string" &&
    CAPTURE_RUNGS.has(value.target_rung) &&
    typeof value.thermal_state === "string" &&
    THERMAL_STATES.has(value.thermal_state) &&
    typeof value.stop_video === "boolean" &&
    typeof value.keep_audio === "boolean" &&
    typeof value.flush_fragment_now === "boolean" &&
    typeof value.flush_durable_before_stop === "boolean" &&
    typeof value.notice_code === "string" &&
    THERMAL_NOTICES.has(value.notice_code) &&
    typeof value.user_message === "string"
  );
}

function isValidIdleTimerDecision(
  value: unknown,
): value is IdleTimerDecisionResponse {
  return (
    isRecord(value) &&
    typeof value.disable_idle_timer === "boolean" &&
    typeof value.reason === "string"
  );
}

function isValidBackgroundUploadStep(
  value: unknown,
): value is BackgroundUploadStepResponse {
  return (
    isRecord(value) &&
    typeof value.action === "string" &&
    BACKGROUND_ACTIONS.has(value.action) &&
    (value.next_part_number === undefined ||
      value.next_part_number === null ||
      (isNonNegInt(value.next_part_number) && value.next_part_number >= 1)) &&
    isNonNegInt(value.remaining_parts) &&
    isFiniteNonNeg(value.presign_remaining_sec) &&
    typeof value.continue_while_suspended === "boolean" &&
    typeof value.reason === "string"
  );
}

function parseSessionDecisionResponse(
  body: unknown,
): NativeCaptureSessionDecisionResponse {
  if (
    !isRecord(body) ||
    typeof body.participant_id !== "string" ||
    !isValidThermalDecision(body.thermal) ||
    !isValidIdleTimerDecision(body.idle_timer) ||
    !isValidBackgroundUploadStep(body.background_upload) ||
    typeof body.audio_protected !== "boolean" ||
    typeof body.video_active !== "boolean" ||
    typeof body.flush_required_now !== "boolean" ||
    typeof body.disable_idle_timer !== "boolean"
  ) {
    throw new Error("The native capture session decision was unreadable.");
  }
  return body as unknown as NativeCaptureSessionDecisionResponse;
}

function parseIosPrivacyAuditResponse(body: unknown): IosPrivacyAuditResponse {
  if (
    !isRecord(body) ||
    typeof body.valid !== "boolean" ||
    !isNullableString(body.info_plist_relpath) ||
    !isNullableString(body.privacy_manifest_relpath) ||
    !isStringArray(body.missing_keys) ||
    !isStringArray(body.invalid_keys) ||
    !isStringArray(body.missing_categories) ||
    !isStringArray(body.invalid_categories) ||
    !isStringArray(body.issues)
  ) {
    throw new Error("The iOS privacy audit response was unreadable.");
  }
  return body as unknown as IosPrivacyAuditResponse;
}

/**
 * Inspect the host's active native video capture backend (or optional platform override).
 */
export async function fetchNativeCaptureBackend(
  options: FetchNativeCaptureBackendOptions,
): Promise<NativeCaptureBackendSnapshot> {
  const clean = requireProjectPath(options.projectPath);
  const hostFamily = options.hostFamily ?? null;
  if (hostFamily !== null && !HOST_FAMILIES.has(hostFamily)) {
    throw new Error("hostFamily must be one of: ios, macos, windows, linux.");
  }
  const url = withProjectPath(
    BACKEND_PATH,
    clean,
    hostFamily ? { host_family: hostFamily } : undefined,
  );
  const res = await apiFetch(
    clean,
    { host: url },
    options.signal ? { signal: options.signal } : undefined,
  );
  const body: unknown = await res.json();
  return parseBackendResponse(body);
}

/**
 * Evaluate audio-sovereign thermal step-down, idle timer lock, and background multipart upload policy.
 */
export async function evaluateNativeCaptureSession(
  options: EvaluateNativeCaptureSessionOptions,
): Promise<NativeCaptureSessionDecisionResponse> {
  const clean = requireProjectPath(options.projectPath);
  const participantId = requireCleanIdentifier(
    options.participantId,
    "Participant ID",
  );
  if (!CAPTURE_RUNGS.has(options.currentRung)) {
    throw new Error("Unsupported capture rung.");
  }
  const thermalState = options.thermalState ?? "nominal";
  if (!THERMAL_STATES.has(thermalState)) {
    throw new Error("Unsupported thermal state.");
  }
  const presignedAtSec = requireFiniteNonNeg(
    options.presignedAtSec ?? 0,
    "Presigned timestamp",
  );
  const nowSec = requireFiniteNonNeg(options.nowSec ?? 0, "Current timestamp");
  if (nowSec < presignedAtSec) {
    throw new Error("Current timestamp must be >= presigned timestamp.");
  }
  const presignTtlSec = requireIntMin(
    options.presignTtlSec ?? DEFAULT_PRESIGN_TTL_SEC,
    1,
    "Presign TTL",
  );
  const refreshLeadSec = requireIntMin(
    options.refreshLeadSec ?? DEFAULT_PRESIGN_REFRESH_LEAD_SEC,
    0,
    "Refresh lead time",
  );
  if (refreshLeadSec >= presignTtlSec) {
    throw new Error("Refresh lead time must be less than presign TTL.");
  }
  const remainingParts = options.remainingPartNumbers ?? [];
  const seenParts = new Set<number>();
  for (const part of remainingParts) {
    if (!Number.isSafeInteger(part) || part < 1 || part > MAX_MULTIPART_PARTS) {
      throw new Error(
        `Part numbers must be whole numbers between 1 and ${MAX_MULTIPART_PARTS}.`,
      );
    }
    if (seenParts.has(part)) {
      throw new Error(`Duplicate part number ${part}.`);
    }
    seenParts.add(part);
  }

  const url = withProjectPath(SESSION_EVALUATE_PATH, clean);
  const payload = {
    participant_id: participantId,
    current_rung: options.currentRung,
    thermal_state: thermalState,
    audio_active: options.audioActive ?? true,
    app_in_foreground: options.appInForeground ?? true,
    is_capturing_video: options.isCapturingVideo ?? true,
    is_finalizing_flush: options.isFinalizingFlush ?? false,
    remaining_part_numbers: [...remainingParts],
    presigned_at_sec: presignedAtSec,
    now_sec: nowSec,
    presign_ttl_sec: presignTtlSec,
    refresh_lead_sec: refreshLeadSec,
    network_available: options.networkAvailable ?? true,
    low_power_mode: options.lowPowerMode ?? false,
    allows_cellular: options.allowsCellular ?? true,
    is_cellular: options.isCellular ?? false,
  };
  const res = await apiFetch(
    clean,
    { host: url },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      ...(options.signal ? { signal: options.signal } : {}),
    },
  );
  const body: unknown = await res.json();
  return parseSessionDecisionResponse(body);
}

/**
 * Audit workspace-contained iOS Info.plist and PrivacyInfo declarations without leaking host paths.
 */
export async function auditIosPrivacyManifest(
  options: AuditIosPrivacyManifestOptions,
): Promise<IosPrivacyAuditResponse> {
  const clean = requireProjectPath(options.projectPath);
  const infoPath = options.infoPlistPath ?? null;
  const infoMap = options.infoPlist ?? null;
  if (infoPath !== null && infoMap !== null) {
    throw new Error("Specify either Info.plist path or inline Info.plist.");
  }
  if (infoPath === null && infoMap === null) {
    throw new Error("An Info.plist path or payload is required.");
  }
  const privPath = options.privacyManifestPath ?? null;
  const privMap = options.privacyManifest ?? null;
  if (privPath !== null && privMap !== null) {
    throw new Error(
      "Specify either privacy manifest path or inline privacy manifest.",
    );
  }
  if (privPath === null && privMap === null) {
    throw new Error("A privacy manifest path or payload is required.");
  }

  const payload: Record<string, unknown> = {};
  if (infoPath !== null) {
    payload.info_plist_path = requireContainedManifestPath(
      infoPath,
      "Info.plist path",
    );
  } else if (infoMap !== null) {
    payload.info_plist = infoMap;
  }
  if (privPath !== null) {
    payload.privacy_manifest_path = requireContainedManifestPath(
      privPath,
      "Privacy manifest path",
    );
  } else if (privMap !== null) {
    payload.privacy_manifest = privMap;
  }
  if (
    options.requiredInfoKeys !== undefined &&
    options.requiredInfoKeys !== null
  ) {
    payload.required_info_keys = requireCleanIdentifierSeq(
      options.requiredInfoKeys,
      "Required Info keys",
    );
  }
  if (
    options.requiredCategories !== undefined &&
    options.requiredCategories !== null
  ) {
    payload.required_categories = requireCleanIdentifierSeq(
      options.requiredCategories,
      "Required privacy categories",
    );
  }

  const url = withProjectPath(IOS_PRIVACY_AUDIT_PATH, clean);
  const res = await apiFetch(
    clean,
    { host: url },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      ...(options.signal ? { signal: options.signal } : {}),
    },
  );
  const body: unknown = await res.json();
  return parseIosPrivacyAuditResponse(body);
}
