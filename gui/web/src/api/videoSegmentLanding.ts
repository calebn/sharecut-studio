import type { SegmentContinuitySpanResponse } from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  CameraContinuityAuditResponse,
  SegmentContinuitySpanResponse,
} from "../types/api.generated";

export type FetchCameraSegmentContinuityOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly takeId?: string | null;
  readonly expectedSegmentCount?: number | null;
  readonly gapEpsilonSec?: number;
  readonly verifyDisk?: boolean;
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

const CAMERAS_PATH = "/api/video/cameras";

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
