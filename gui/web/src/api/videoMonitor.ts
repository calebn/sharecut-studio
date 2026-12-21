import type {
  VideoCameraResponse,
  VideoCamerasResponse,
  VideoManifestResponse,
  VideoProxyBuildResponse,
  VideoStillResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  VideoCameraFramingResponse,
  VideoCameraMediaResponse,
  VideoCameraResponse,
  VideoCameraSyncSummaryResponse,
  VideoCamerasResponse,
  VideoManifestResponse,
  VideoManifestSegmentResponse,
  VideoManifestSpriteResponse,
  VideoManifestStillResponse,
  VideoProxyBuildResponse,
  VideoProxyJobOutcomeResponse,
  VideoStillResponse,
} from "../types/api.generated";

export type VideoCamerasSnapshot = {
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
};

export type BuildVideoProxiesOptions = {
  readonly playheadSec?: number;
  readonly include1080p?: boolean;
  readonly maxJobs?: number;
};

const CAMERAS_PATH = "/api/video/cameras";
const MANIFEST_PATH = "/api/video/manifest";
const PROXIES_PATH = "/api/video/proxies";
const STILL_PATH = "/api/video/still";

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireQuickFp(quickFp: string): string {
  const clean = quickFp.trim();
  if (!clean) {
    throw new Error("A camera media fingerprint is required.");
  }
  return clean;
}

function withProjectPath(
  base: string,
  projectPath: string,
  extra?: Readonly<Record<string, string>>,
): string {
  const clean = requireProjectPath(projectPath);
  const params = new URLSearchParams();
  if (extra) {
    for (const [key, value] of Object.entries(extra)) {
      params.set(key, value);
    }
  }
  params.set("path", clean);
  return `${base}?${params.toString()}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNonNeg(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isValidProxyOutcome(entry: unknown): boolean {
  return (
    isRecord(entry) &&
    typeof entry.asset_key === "string" &&
    entry.asset_key.trim().length > 0 &&
    typeof entry.kind === "string" &&
    entry.kind.trim().length > 0 &&
    (entry.tier === undefined ||
      entry.tier === null ||
      typeof entry.tier === "string") &&
    typeof entry.status === "string" &&
    entry.status.trim().length > 0 &&
    isNonNegInt(entry.byte_size) &&
    (entry.reason === undefined ||
      entry.reason === null ||
      typeof entry.reason === "string")
  );
}

function isValidProxyBuild(body: unknown): body is VideoProxyBuildResponse {
  return (
    isRecord(body) &&
    typeof body.quick_fp === "string" &&
    body.quick_fp.trim().length > 0 &&
    Array.isArray(body.outcomes) &&
    body.outcomes.every(isValidProxyOutcome) &&
    isNonNegInt(body.built) &&
    isNonNegInt(body.cached) &&
    isNonNegInt(body.failed) &&
    typeof body.cancelled === "boolean" &&
    typeof body.redirected_for_cloud_sync === "boolean"
  );
}

function isValidCameraFraming(value: unknown): boolean {
  return (
    isRecord(value) &&
    (value.aspect === "16:9" ||
      value.aspect === "9:16" ||
      value.aspect === "1:1") &&
    typeof value.cx === "number" &&
    Number.isFinite(value.cx) &&
    value.cx >= 0 &&
    value.cx <= 1 &&
    typeof value.cy === "number" &&
    Number.isFinite(value.cy) &&
    value.cy >= 0 &&
    value.cy <= 1 &&
    typeof value.zoom === "number" &&
    Number.isFinite(value.zoom) &&
    value.zoom >= 1
  );
}

function isValidCamera(entry: unknown): entry is VideoCameraResponse {
  return (
    isRecord(entry) &&
    typeof entry.camera_id === "string" &&
    entry.camera_id.trim().length > 0 &&
    typeof entry.label === "string" &&
    typeof entry.follows_track_id === "string" &&
    typeof entry.wide === "boolean" &&
    Array.isArray(entry.media) &&
    (entry.framing_default === undefined ||
      entry.framing_default === null ||
      isValidCameraFraming(entry.framing_default))
  );
}

function isValidManifest(body: unknown): body is VideoManifestResponse {
  return (
    isRecord(body) &&
    typeof body.schema_version === "number" &&
    Number.isFinite(body.schema_version) &&
    typeof body.audience === "string" &&
    typeof body.quick_fp === "string" &&
    body.quick_fp.trim().length > 0 &&
    isFiniteNonNeg(body.duration_sec) &&
    isRecord(body.tiers) &&
    Array.isArray(body.sprites) &&
    Array.isArray(body.stills) &&
    typeof body.manifest_version === "string"
  );
}

function isValidStill(body: unknown): body is VideoStillResponse {
  return (
    isRecord(body) &&
    typeof body.quick_fp === "string" &&
    body.quick_fp.trim().length > 0 &&
    typeof body.asset_key === "string" &&
    body.asset_key.trim().length > 0 &&
    isFiniteNonNeg(body.pts_ms) &&
    isFiniteNonNeg(body.byte_size) &&
    typeof body.cached === "boolean" &&
    typeof body.within_budget === "boolean"
  );
}

/** Host-only camera roster for the active episode; `{ visible: false, cameras: [] }` on audio-only or disabled host. */
export async function fetchVideoCameras(
  projectPath: string,
  signal?: AbortSignal,
): Promise<VideoCamerasSnapshot> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(CAMERAS_PATH, projectPath) },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isRecord(body)) {
    throw new Error("The project camera list was unreadable.");
  }
  const typed = body as VideoCamerasResponse;
  if (typed.visible !== undefined && typeof typed.visible !== "boolean") {
    throw new Error("The project camera list was unreadable.");
  }
  if (typed.visible === false) {
    return { visible: false, cameras: [] };
  }
  const rawCameras = typed.cameras ?? [];
  if (!Array.isArray(rawCameras) || !rawCameras.every(isValidCamera)) {
    throw new Error("The project camera list was unreadable.");
  }
  const visible = typed.visible ?? rawCameras.length > 0;
  return {
    visible,
    cameras: visible ? rawCameras : [],
  };
}

/** Host-only frame-source manifest for one camera `quick_fp`. */
export async function fetchVideoManifest(
  projectPath: string,
  quickFp: string,
  signal?: AbortSignal,
): Promise<VideoManifestResponse> {
  const cleanFp = requireQuickFp(quickFp);
  const res = await apiFetch(
    projectPath,
    {
      host: withProjectPath(
        `${MANIFEST_PATH}/${encodeURIComponent(cleanFp)}`,
        projectPath,
      ),
    },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isValidManifest(body)) {
    throw new Error("The camera frame manifest was unreadable.");
  }
  return body;
}

/** Host-only full-res still probe/extract at `sourceSec` for one camera `quick_fp`. */
export async function fetchVideoStill(
  projectPath: string,
  quickFp: string,
  sourceSec: number,
  signal?: AbortSignal,
): Promise<VideoStillResponse> {
  const cleanFp = requireQuickFp(quickFp);
  if (!isFiniteNonNeg(sourceSec)) {
    throw new Error("A non-negative frame time is required.");
  }
  const res = await apiFetch(
    projectPath,
    {
      host: withProjectPath(
        `${STILL_PATH}/${encodeURIComponent(cleanFp)}`,
        projectPath,
        { source_sec: String(sourceSec) },
      ),
    },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (!isValidStill(body)) {
    throw new Error("The video frame still response was unreadable.");
  }
  return body;
}

/** Host-only build of playable proxy segments and scrubbing sprites for one camera `quick_fp`. */
export async function buildVideoProxies(
  projectPath: string,
  quickFp: string,
  options: BuildVideoProxiesOptions = {},
  signal?: AbortSignal,
): Promise<VideoProxyBuildResponse> {
  const cleanFp = requireQuickFp(quickFp);
  const playheadSec = options.playheadSec ?? 0;
  if (!isFiniteNonNeg(playheadSec)) {
    throw new Error("A non-negative playhead time is required.");
  }
  if (options.maxJobs !== undefined && !isNonNegInt(options.maxJobs)) {
    throw new Error("Max jobs must be a non-negative whole number.");
  }
  const payload: {
    playhead_sec: number;
    include_1080p: boolean;
    max_jobs?: number;
  } = {
    playhead_sec: playheadSec,
    include_1080p: Boolean(options.include1080p),
  };
  if (options.maxJobs !== undefined) {
    payload.max_jobs = options.maxJobs;
  }
  const res = await apiFetch(
    projectPath,
    {
      host: withProjectPath(
        `${PROXIES_PATH}/${encodeURIComponent(cleanFp)}/build`,
        projectPath,
      ),
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidProxyBuild(body)) {
    throw new Error("The video proxy build response was unreadable.");
  }
  return body;
}
