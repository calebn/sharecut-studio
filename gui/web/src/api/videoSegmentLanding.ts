import type {
  CameraContinuityAuditResponse,
  LandVideoSegmentResponse,
  ReclaimBlockReason,
  SegmentContinuitySpanResponse,
  SegmentReclaimEvaluationResponse,
  SegmentTransportResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  CameraContinuityAuditResponse,
  LandVideoSegmentResponse,
  ReclaimBlockReason,
  SegmentContinuitySpanResponse,
  SegmentReclaimEvaluationResponse,
  SegmentTransportResponse,
} from "../types/api.generated";

export type SegmentLandingTransportKind = SegmentTransportResponse["transport"];
export type SegmentLandingNoticeCode = SegmentTransportResponse["notice_code"];

export type SelectSegmentLandingTransportOptions = {
  readonly projectPath: string;
  readonly bucketConfigured: boolean;
  readonly localCandidateType?: string | null;
  readonly remoteCandidateType?: string | null;
  readonly pairSucceeded?: boolean;
  readonly pairNominated?: boolean;
  readonly relayPairDetected?: boolean;
  readonly signal?: AbortSignal;
};

export type SegmentLedgerAnchorInput = {
  readonly media_pts_sec: number;
  readonly lead_sec: number;
};

export type LandVideoSegmentOptions = {
  readonly projectPath: string;
  readonly takeId: string;
  readonly participantId: string;
  readonly cameraId: string;
  readonly segmentIndex: number;
  readonly rungId: string;
  readonly width: number;
  readonly height: number;
  readonly fps: number;
  readonly startSessionSec: number;
  readonly durationSec: number;
  readonly sha256: string;
  readonly segmentPath: string;
  readonly quickFp?: string | null;
  readonly codec?: string;
  readonly leadSourceId?: string | null;
  readonly ledgerAnchors?: readonly SegmentLedgerAnchorInput[];
  readonly expectedBytes?: number | null;
  readonly expectedSegmentCount?: number | null;
  readonly signal?: AbortSignal;
};

export type FetchCameraSegmentContinuityOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly takeId?: string | null;
  readonly expectedSegmentCount?: number | null;
  readonly gapEpsilonSec?: number;
  readonly verifyDisk?: boolean;
  readonly signal?: AbortSignal;
};

export type EvaluateCameraSegmentReclaimOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly takeId: string;
  readonly segmentIndex: number;
  readonly fileAckReceived?: boolean;
  readonly isActiveCapture?: boolean;
  readonly alreadyReclaimed?: boolean;
  readonly durableBytes?: number | null;
  readonly verifyDiskSha256?: boolean;
  readonly signal?: AbortSignal;
};

export type CameraSegmentContinuitySnapshot = {
  readonly visible: boolean;
  readonly take_id: string;
  readonly camera_id: string;
  readonly spans: readonly SegmentContinuitySpanResponse[];
  readonly rung_sequence: readonly string[];
  readonly rung_transition_count: number;
  readonly missing_segment_indices: readonly number[];
  readonly has_gaps: boolean;
  readonly total_playable_duration_sec: number;
  readonly remux_required: boolean;
};

const TRANSPORT_PATH = "/api/video/segments/transport";
const LAND_PATH = "/api/video/segments/land";
const CAMERAS_PATH = "/api/video/cameras";

const TRANSPORT_KINDS = new Set<string>([
  "bucket_multipart",
  "direct_datachannel",
  "hold_on_device",
]);
const NOTICE_CODES = new Set<string>([
  "bucket_ready",
  "direct_pair_verified",
  "relay_pair_refused",
  "direct_pair_unverified",
  "no_bucket_and_no_direct_pair",
]);
const RECLAIM_REASONS = new Set<string>([
  "missing_file_ack",
  "not_host_landed",
  "land_failed",
  "sha256_unverified",
  "missing_landed_media_id",
  "sync_row_missing",
  "active_capture_segment",
]);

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
    throw new Error(`A ${label} is required.`);
  }
  return clean;
}

function requireNonNegInt(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new Error(`${label} must be zero or a positive whole number.`);
  }
  return value;
}

function requirePositiveInt(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new Error(`${label} must be a positive whole number.`);
  }
  return value;
}

function requireFinite(value: number, label: string): number {
  if (!Number.isFinite(value)) {
    throw new Error(`${label} must be a finite number.`);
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

function isFiniteNum(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((v) => typeof v === "string");
}

function isNonNegIntArray(value: unknown): value is number[] {
  return Array.isArray(value) && value.every(isNonNegInt);
}

function isNullableString(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function isValidContinuitySpan(
  value: unknown,
): value is SegmentContinuitySpanResponse {
  return (
    isRecord(value) &&
    isNonNegInt(value.segment_index) &&
    typeof value.media_id === "string" &&
    typeof value.rung_id === "string" &&
    isNonNegInt(value.width) &&
    isNonNegInt(value.height) &&
    isFiniteNum(value.fps) &&
    isFiniteNum(value.timeline_start_sec) &&
    isFiniteNum(value.timeline_end_sec) &&
    typeof value.is_rung_transition === "boolean" &&
    isFiniteNum(value.gap_before_sec)
  );
}

function parseContinuityAudit(body: unknown): CameraSegmentContinuitySnapshot {
  if (!isRecord(body) || typeof body.visible !== "boolean") {
    throw new Error("The camera segment continuity response was unreadable.");
  }
  if (
    (body.take_id !== undefined && typeof body.take_id !== "string") ||
    (body.camera_id !== undefined && typeof body.camera_id !== "string") ||
    (body.spans !== undefined &&
      (!Array.isArray(body.spans) ||
        !body.spans.every(isValidContinuitySpan))) ||
    (body.rung_sequence !== undefined && !isStringArray(body.rung_sequence)) ||
    (body.rung_transition_count !== undefined &&
      !isNonNegInt(body.rung_transition_count)) ||
    (body.missing_segment_indices !== undefined &&
      !isNonNegIntArray(body.missing_segment_indices)) ||
    (body.has_gaps !== undefined && typeof body.has_gaps !== "boolean") ||
    (body.total_playable_duration_sec !== undefined &&
      !isFiniteNum(body.total_playable_duration_sec)) ||
    (body.remux_required !== undefined &&
      typeof body.remux_required !== "boolean")
  ) {
    throw new Error("The camera segment continuity response was unreadable.");
  }
  if (!body.visible) {
    return {
      visible: false,
      take_id: "",
      camera_id: "",
      spans: [],
      rung_sequence: [],
      rung_transition_count: 0,
      missing_segment_indices: [],
      has_gaps: false,
      total_playable_duration_sec: 0,
      remux_required: false,
    };
  }
  return {
    visible: true,
    take_id: (body.take_id as string | undefined) ?? "",
    camera_id: (body.camera_id as string | undefined) ?? "",
    spans: (body.spans as SegmentContinuitySpanResponse[] | undefined) ?? [],
    rung_sequence: (body.rung_sequence as string[] | undefined) ?? [],
    rung_transition_count:
      (body.rung_transition_count as number | undefined) ?? 0,
    missing_segment_indices:
      (body.missing_segment_indices as number[] | undefined) ?? [],
    has_gaps: Boolean(body.has_gaps),
    total_playable_duration_sec:
      (body.total_playable_duration_sec as number | undefined) ?? 0,
    remux_required: Boolean(body.remux_required),
  };
}

function parseTransportResponse(body: unknown): SegmentTransportResponse {
  if (
    !isRecord(body) ||
    typeof body.transport !== "string" ||
    !TRANSPORT_KINDS.has(body.transport) ||
    typeof body.allowed_to_send !== "boolean" ||
    typeof body.hold_bytes_on_device !== "boolean" ||
    typeof body.notice_code !== "string" ||
    !NOTICE_CODES.has(body.notice_code) ||
    typeof body.guest_message !== "string" ||
    typeof body.host_notice !== "string" ||
    !isNullableString(body.local_candidate_type) ||
    !isNullableString(body.remote_candidate_type)
  ) {
    throw new Error("The segment transport decision response was unreadable.");
  }
  return body as unknown as SegmentTransportResponse;
}

function parseLandResponse(body: unknown): LandVideoSegmentResponse {
  if (
    !isRecord(body) ||
    typeof body.media_id !== "string" ||
    typeof body.source_id !== "string" ||
    typeof body.camera_id !== "string" ||
    typeof body.take_id !== "string" ||
    !isNonNegInt(body.segment_index) ||
    typeof body.rung_id !== "string" ||
    typeof body.relpath !== "string" ||
    typeof body.sha256 !== "string" ||
    typeof body.quick_fp !== "string" ||
    !isNonNegInt(body.durable_bytes) ||
    typeof body.deduplicated !== "boolean" ||
    (body.sync_method !== "ledger" && body.sync_method !== "timecode") ||
    !isFiniteNum(body.sync_confidence) ||
    typeof body.synced !== "boolean" ||
    !isNonNegIntArray(body.missing_segment_indices)
  ) {
    throw new Error("The landed video segment response was unreadable.");
  }
  const continuity = parseContinuityAudit(
    body.continuity,
  ) as CameraContinuityAuditResponse;
  return {
    ...(body as unknown as LandVideoSegmentResponse),
    continuity,
  };
}

function parseReclaimResponse(body: unknown): SegmentReclaimEvaluationResponse {
  if (
    !isRecord(body) ||
    typeof body.take_id !== "string" ||
    typeof body.camera_id !== "string" ||
    !isNonNegInt(body.segment_index) ||
    typeof body.reclaimable !== "boolean" ||
    !isNonNegInt(body.reclaimable_bytes) ||
    !Array.isArray(body.blocking_reasons) ||
    !body.blocking_reasons.every(
      (reason): reason is ReclaimBlockReason =>
        typeof reason === "string" && RECLAIM_REASONS.has(reason),
    ) ||
    typeof body.host_landed !== "boolean" ||
    typeof body.sha256_verified !== "boolean" ||
    typeof body.sync_row_recorded !== "boolean" ||
    !isNullableString(body.landed_media_id)
  ) {
    throw new Error("The segment reclaim response was unreadable.");
  }
  return body as unknown as SegmentReclaimEvaluationResponse;
}

/**
 * Selects segment landing transport (`bucket_multipart`, `direct_datachannel`,
 * or `hold_on_device`), refusing TURN relay pairs cleanly.
 */
export async function selectSegmentLandingTransport(
  options: SelectSegmentLandingTransportOptions,
): Promise<SegmentTransportResponse> {
  const cleanPath = requireProjectPath(options.projectPath);
  const payload = {
    bucket_configured: Boolean(options.bucketConfigured),
    local_candidate_type: options.localCandidateType ?? null,
    remote_candidate_type: options.remoteCandidateType ?? null,
    pair_succeeded: Boolean(options.pairSucceeded),
    pair_nominated: Boolean(options.pairNominated),
    relay_pair_detected: Boolean(options.relayPairDetected),
  };
  const res = await apiFetch(
    cleanPath,
    { host: withProjectPath(TRANSPORT_PATH, cleanPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseTransportResponse(body);
}

/**
 * Lands a verified 5-minute video segment on the host and returns updated
 * per-camera continuity.
 */
export async function landVideoSegment(
  options: LandVideoSegmentOptions,
): Promise<LandVideoSegmentResponse> {
  const cleanPath = requireProjectPath(options.projectPath);
  const takeId = requireNonEmpty(options.takeId, "take ID");
  const participantId = requireNonEmpty(
    options.participantId,
    "participant ID",
  );
  const cameraId = requireNonEmpty(options.cameraId, "camera ID");
  const segmentIndex = requireNonNegInt(options.segmentIndex, "Segment index");
  const rungId = requireNonEmpty(options.rungId, "rung ID");
  const width = requirePositiveInt(options.width, "Width");
  const height = requirePositiveInt(options.height, "Height");
  const fps = requireFinite(options.fps, "FPS");
  const startSessionSec = requireFinite(
    options.startSessionSec,
    "Start session time",
  );
  const durationSec = requireFinite(options.durationSec, "Duration");
  const sha256 = requireNonEmpty(options.sha256, "SHA-256 digest");
  const segmentPath = requireNonEmpty(options.segmentPath, "segment path");

  const ledgerAnchors = options.ledgerAnchors
    ? options.ledgerAnchors.map((anchor) => ({
        media_pts_sec: requireFinite(anchor.media_pts_sec, "Anchor PTS"),
        lead_sec: requireFinite(anchor.lead_sec, "Anchor lead time"),
      }))
    : [];
  const expectedBytes =
    options.expectedBytes != null
      ? requireNonNegInt(options.expectedBytes, "Expected bytes")
      : null;
  const expectedSegmentCount =
    options.expectedSegmentCount != null
      ? requireNonNegInt(options.expectedSegmentCount, "Expected segment count")
      : null;

  const payload = {
    take_id: takeId,
    participant_id: participantId,
    camera_id: cameraId,
    segment_index: segmentIndex,
    rung_id: rungId,
    width,
    height,
    fps,
    start_session_sec: startSessionSec,
    duration_sec: durationSec,
    sha256,
    segment_path: segmentPath,
    quick_fp: options.quickFp ?? null,
    codec: options.codec ?? "h264",
    lead_source_id: options.leadSourceId ?? null,
    ledger_anchors: ledgerAnchors,
    expected_bytes: expectedBytes,
    expected_segment_count: expectedSegmentCount,
  };
  const res = await apiFetch(
    cleanPath,
    { host: withProjectPath(LAND_PATH, cleanPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseLandResponse(body);
}

/**
 * Fetches ordered segment continuity audit for one host camera; returns
 * `{ visible: false, ... }` when video is disabled or project has no video.
 */
export async function fetchCameraSegmentContinuity(
  options: FetchCameraSegmentContinuityOptions,
): Promise<CameraSegmentContinuitySnapshot> {
  const cleanPath = requireProjectPath(options.projectPath);
  const cleanCameraId = requireNonEmpty(options.cameraId, "camera ID");
  const extra: Record<string, string> = {};
  if (options.takeId?.trim()) {
    extra.take_id = options.takeId.trim();
  }
  if (options.expectedSegmentCount != null) {
    extra.expected_segment_count = String(
      requireNonNegInt(options.expectedSegmentCount, "Expected segment count"),
    );
  }
  if (options.gapEpsilonSec !== undefined) {
    extra.gap_epsilon_sec = String(
      requireFinite(options.gapEpsilonSec, "Gap epsilon"),
    );
  }
  if (options.verifyDisk !== undefined) {
    extra.verify_disk = options.verifyDisk ? "true" : "false";
  }

  const res = await apiFetch(
    cleanPath,
    {
      host: withProjectPath(
        `${CAMERAS_PATH}/${encodeURIComponent(cleanCameraId)}/segments/continuity`,
        cleanPath,
        extra,
      ),
    },
    { signal: options.signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  return parseContinuityAudit(body);
}

/**
 * Evaluates two-gate keeper reclaim safety for one landed camera segment.
 */
export async function evaluateCameraSegmentReclaim(
  options: EvaluateCameraSegmentReclaimOptions,
): Promise<SegmentReclaimEvaluationResponse> {
  const cleanPath = requireProjectPath(options.projectPath);
  const cleanCameraId = requireNonEmpty(options.cameraId, "camera ID");
  const takeId = requireNonEmpty(options.takeId, "take ID");
  const segmentIndex = requireNonNegInt(options.segmentIndex, "Segment index");
  const durableBytes =
    options.durableBytes != null
      ? requireNonNegInt(options.durableBytes, "Durable bytes")
      : null;
  const payload = {
    take_id: takeId,
    segment_index: segmentIndex,
    file_ack_received: Boolean(options.fileAckReceived),
    is_active_capture: Boolean(options.isActiveCapture),
    already_reclaimed: Boolean(options.alreadyReclaimed),
    durable_bytes: durableBytes,
    verify_disk_sha256: options.verifyDiskSha256 ?? true,
  };
  const res = await apiFetch(
    cleanPath,
    {
      host: withProjectPath(
        `${CAMERAS_PATH}/${encodeURIComponent(cleanCameraId)}/segments/reclaim`,
        cleanPath,
      ),
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseReclaimResponse(body);
}
