import type {
  VideoCameraResponse,
  VideoCamerasResponse,
  VideoManifestResponse,
  VideoStillResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  VideoCameraMediaResponse,
  VideoCameraResponse,
  VideoCameraSyncSummaryResponse,
  VideoCamerasResponse,
  VideoManifestResponse,
  VideoManifestSegmentResponse,
  VideoManifestSpriteResponse,
  VideoManifestStillResponse,
  VideoStillResponse,
} from "../types/api.generated";

export type VideoCamerasSnapshot = {
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
};

const CAMERAS_PATH = "/api/video/cameras";
const MANIFEST_PATH = "/api/video/manifest";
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

function isValidCamera(entry: unknown): entry is VideoCameraResponse {
  return (
    isRecord(entry) &&
    typeof entry.camera_id === "string" &&
    entry.camera_id.trim().length > 0 &&
    typeof entry.label === "string" &&
    typeof entry.follows_track_id === "string" &&
    typeof entry.wide === "boolean" &&
    Array.isArray(entry.media)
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
