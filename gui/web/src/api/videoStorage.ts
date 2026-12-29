import type {
  VideoCacheEvictionResponse,
  VideoCamerasResponse,
  VideoOtherPreviewsClearResponse,
  VideoOtherPreviewsResponse,
  VideoProxyStorageResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  VideoCacheEvictionResponse,
  VideoOtherPreviewsClearResponse,
  VideoOtherPreviewsResponse,
  VideoProxyStorageResponse,
};

export type EvictVideoStorageOptions = {
  projectPath: string;
  targetBytes?: number | null;
  activeQuickFps?: readonly string[];
  /** False clears the active cameras' 1080p files too. */
  keepFullHd?: boolean;
};

const STORAGE_PATH = "/api/video/storage";
const EVICT_PATH = "/api/video/storage/evict";
const OTHERS_PATH = "/api/video/storage/others";
const CLEAR_OTHERS_PATH = "/api/video/storage/others/clear";
const CAMERAS_PATH = "/api/video/cameras";

function withProjectPath(base: string, projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return `${base}?path=${encodeURIComponent(clean)}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isStorageStatus(body: unknown): body is VideoProxyStorageResponse {
  return isRecord(body) && typeof body.visible === "boolean";
}

function isEvictionResult(body: unknown): body is VideoCacheEvictionResponse {
  if (!isRecord(body)) return false;
  return (
    Array.isArray(body.evicted_quick_fps) &&
    Array.isArray(body.skipped_active_quick_fps) &&
    Array.isArray(body.skipped_unsafe_entries) &&
    isFiniteNumber(body.bytes_freed) &&
    isFiniteNumber(body.bytes_before) &&
    isFiniteNumber(body.bytes_after) &&
    isFiniteNumber(body.budget_bytes)
  );
}

/**
 * Host-only video proxy cache usage and budget breakdown for the open episode.
 * With `keepFullHd` false, its 1080p files count as reclaimable.
 */
export async function fetchVideoStorage(
  projectPath: string,
  signal?: AbortSignal,
  keepFullHd = true,
): Promise<VideoProxyStorageResponse> {
  const url = withProjectPath(STORAGE_PATH, projectPath);
  const res = await apiFetch(
    projectPath,
    { host: keepFullHd ? url : `${url}&keep_1080p=false` },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isStorageStatus(body)) {
    throw new Error("The video cache status was unreadable.");
  }
  return body;
}

/** Deduplicated non-empty `quick_fp` values for cameras attached to the active episode. */
export async function fetchActiveVideoQuickFps(
  projectPath: string,
  signal?: AbortSignal,
): Promise<readonly string[]> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(CAMERAS_PATH, projectPath) },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isRecord(body)) {
    throw new Error("The project camera list was unreadable.");
  }
  const cameras = (body as VideoCamerasResponse).cameras;
  if (cameras === undefined || cameras === null) return [];
  if (!Array.isArray(cameras)) {
    throw new Error("The project camera list was unreadable.");
  }
  const seen = new Set<string>();
  for (const camera of cameras) {
    if (!isRecord(camera) || !Array.isArray(camera.media)) continue;
    for (const item of camera.media) {
      if (!isRecord(item) || typeof item.quick_fp !== "string") continue;
      const fp = item.quick_fp.trim();
      if (fp.length > 0) seen.add(fp);
    }
  }
  return [...seen];
}

/** Clear inactive video cache entries while keeping active episode proxies pinned. */
export async function evictVideoStorage(
  options: EvictVideoStorageOptions,
): Promise<VideoCacheEvictionResponse> {
  const payload: Record<string, unknown> = {
    active_quick_fps: [...(options.activeQuickFps ?? [])],
  };
  if (options.targetBytes !== undefined) {
    payload.target_bytes = options.targetBytes;
  }
  if (options.keepFullHd === false) payload.keep_1080p = false;
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(EVICT_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const body: unknown = await res.json();
  if (!isEvictionResult(body)) {
    throw new Error("The video cache cleanup result was unreadable.");
  }
  return body;
}

function isOtherPreviews(body: unknown): body is VideoOtherPreviewsResponse {
  return (
    isRecord(body) &&
    isFiniteNumber(body.episodes) &&
    isFiniteNumber(body.bytes) &&
    isFiniteNumber(body.freeable_bytes) &&
    isFiniteNumber(body.counted_bytes) &&
    isFiniteNumber(body.episodes_not_counted)
  );
}

/**
 * What the previews of every episode but this one take. The host reads their folders for it, or
 * uses a count of the last minutes unless `again`. It stops when `signal` aborts.
 */
export async function fetchOtherPreviews(
  projectPath: string,
  signal?: AbortSignal,
  again = false,
): Promise<VideoOtherPreviewsResponse> {
  const url = withProjectPath(OTHERS_PATH, projectPath);
  const res = await apiFetch(
    projectPath,
    { host: again ? `${url}&again=true` : url },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isOtherPreviews(body)) {
    throw new Error("The size of the other episodes' previews was unreadable.");
  }
  return body;
}

function isOtherPreviewsCleared(
  body: unknown,
): body is VideoOtherPreviewsClearResponse {
  return (
    isRecord(body) &&
    isFiniteNumber(body.bytes_freed) &&
    isFiniteNumber(body.episodes_not_reached)
  );
}

/** Clear the previews of every episode but this one. */
export async function clearOtherPreviews(
  projectPath: string,
): Promise<VideoOtherPreviewsClearResponse> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(CLEAR_OTHERS_PATH, projectPath) },
    { method: "POST" },
  );
  const body: unknown = await res.json();
  if (!isOtherPreviewsCleared(body)) {
    throw new Error("The video cache cleanup result was unreadable.");
  }
  return body;
}
