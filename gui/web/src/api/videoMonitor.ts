import type {
  VideoCameraPrepareResponse,
  VideoCameraResponse,
  VideoCamerasResponse,
  VideoCameraTimelineResponse,
  VideoManifestResponse,
  VideoStillResponse,
  VideoTimelineResponse,
} from "../types/api.generated";
import { randomUuid } from "../utils/randomUuid";
import { apiFetch } from "./http";

export type {
  VideoCameraMediaResponse,
  VideoCameraPrepareResponse,
  VideoCameraResponse,
  VideoCameraSyncSummaryResponse,
  VideoCamerasResponse,
  VideoCameraTimelineResponse,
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

/** One stretch of the show with the same cameras on screen. */
export type ShowPictureRow = NonNullable<
  VideoTimelineResponse["picture"]
>[number];

/** Where a camera is away: what a live switch shows there when none of its own has a picture. */
export type StandInRow = NonNullable<
  VideoTimelineResponse["stand_ins"]
>[number];

export type ShowTimelines = {
  /** Where the show reads each camera's files, by `camera_id`. */
  readonly cameras: Readonly<Record<string, VideoCameraTimelineResponse>>;
  readonly picture: readonly ShowPictureRow[];
  readonly standIns: readonly StandInRow[];
};

const CAMERAS_PATH = "/api/video/cameras";
const MANIFEST_PATH = "/api/video/manifest";
const PREPARE_PATH = "/api/video/prepare";
const STILL_PATH = "/api/video/still";
const TIMELINE_PATH = "/api/video/timeline";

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

const PREPARE_STATES: ReadonlySet<unknown> = new Set<
  VideoCameraPrepareResponse["state"]
>(["idle", "building", "ready", "failed", "cancelled"]);

function isValidPrepareRow(
  entry: unknown,
): entry is VideoCameraPrepareResponse {
  return (
    isRecord(entry) &&
    typeof entry.quick_fp === "string" &&
    entry.quick_fp.trim().length > 0 &&
    PREPARE_STATES.has(entry.state) &&
    isNonNegInt(entry.done) &&
    isNonNegInt(entry.total)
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
    isFiniteNonNeg(body.dropped)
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

function isValidTimeline(entry: unknown): entry is VideoCameraTimelineResponse {
  if (
    !isRecord(entry) ||
    typeof entry.camera_id !== "string" ||
    typeof entry.synced !== "boolean" ||
    !Array.isArray(entry.files) ||
    !Array.isArray(entry.spans)
  ) {
    return false;
  }
  const { files } = entry;
  return entry.spans.every(
    (row) =>
      Array.isArray(row) &&
      row.length === 5 &&
      row.every(isFiniteNonNeg) &&
      typeof files.at(row[2] ?? -1) === "string",
  );
}

function isValidPictureRow(row: unknown): row is ShowPictureRow {
  return (
    Array.isArray(row) &&
    row.length === 4 &&
    isFiniteNonNeg(row[0]) &&
    isFiniteNonNeg(row[1]) &&
    (row[2] === null || typeof row[2] === "string") &&
    Array.isArray(row[3]) &&
    row[3].every((cameraId) => typeof cameraId === "string")
  );
}

function isValidStandIn(row: unknown): row is StandInRow {
  return (
    Array.isArray(row) &&
    row.length === 3 &&
    isFiniteNonNeg(row[0]) &&
    isFiniteNonNeg(row[1]) &&
    (row[2] === null || typeof row[2] === "string")
  );
}

/** Where the edited show reads each camera's files, and what it has on screen. */
export async function fetchCameraTimelines(
  projectPath: string,
  signal?: AbortSignal,
): Promise<ShowTimelines> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(TIMELINE_PATH, projectPath) },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  const {
    cameras = [],
    picture = [],
    stand_ins: standIns = [],
  } = isRecord(body) ? body : { cameras: null };
  if (
    !Array.isArray(cameras) ||
    !cameras.every(isValidTimeline) ||
    !Array.isArray(picture) ||
    !picture.every(isValidPictureRow) ||
    !Array.isArray(standIns) ||
    !standIns.every(isValidStandIn)
  ) {
    throw new Error("The camera timing was unreadable.");
  }
  return {
    cameras: Object.fromEntries(cameras.map((row) => [row.camera_id, row])),
    picture,
    standIns,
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

/**
 * The original's frame on screen at `sourceSec` of one camera file. Without `keep`
 * it is only for the paused monitor: guests never get it and the host drops old ones.
 */
export async function fetchVideoStill(
  projectPath: string,
  quickFp: string,
  sourceSec: number,
  { keep = true, signal }: { keep?: boolean; signal?: AbortSignal } = {},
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
        { source_sec: String(sourceSec), ...(keep ? {} : { keep: "false" }) },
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

async function prepareRequest(
  path: string,
  projectPath: string,
  init: RequestInit,
  params: Record<string, string> = {},
): Promise<readonly VideoCameraPrepareResponse[]> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(path, projectPath, params) },
    init,
  );
  const body: unknown = await res.json();
  const cameras = isRecord(body) ? (body.cameras ?? []) : null;
  if (!Array.isArray(cameras) || !cameras.every(isValidPrepareRow)) {
    throw new Error("The video preparation status was unreadable.");
  }
  return cameras;
}

/** Which files a screen counts: the 1080p ones only where it plays them. */
type PrepareCount = { readonly fullHd?: boolean };

/** How many previews each camera has, and whether the host is building the rest. */
export async function fetchVideoPrepare(
  projectPath: string,
  signal?: AbortSignal,
  { fullHd }: PrepareCount = {},
): Promise<readonly VideoCameraPrepareResponse[]> {
  const params: Record<string, string> = fullHd
    ? { include_1080p: "true" }
    : {};
  return prepareRequest(
    PREPARE_PATH,
    projectPath,
    { signal, cache: "no-store" },
    params,
  );
}

/**
 * Build the missing previews of every camera in the background, nearest the
 * playhead first. Safe to repeat: a running build follows the new playhead, and
 * one that failed or was cancelled starts again only with `retry`. `fullHd` adds
 * the 1080p files.
 */
export async function startVideoPrepare(
  projectPath: string,
  options: PrepareCount & {
    readonly playheadSec: number;
    readonly retry?: boolean;
  },
  signal?: AbortSignal,
): Promise<readonly VideoCameraPrepareResponse[]> {
  if (!isFiniteNonNeg(options.playheadSec)) {
    throw new Error("A non-negative playhead time is required.");
  }
  return prepareRequest(PREPARE_PATH, projectPath, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      playhead_sec: options.playheadSec,
      retry: Boolean(options.retry),
      include_1080p: Boolean(options.fullHd),
      screen: SCREEN,
    }),
    signal,
  });
}

/** Tells this window's playhead from those of other open windows and phones. */
const SCREEN = randomUuid();

/** Stop building previews, or with `onlyFullHd` just the 1080p ones; the finished ones stay. */
export async function cancelVideoPrepare(
  projectPath: string,
  signal?: AbortSignal,
  { fullHd, onlyFullHd }: PrepareCount & { readonly onlyFullHd?: boolean } = {},
): Promise<readonly VideoCameraPrepareResponse[]> {
  const params: Record<string, string> = {};
  if (fullHd) params.include_1080p = "true";
  if (onlyFullHd) params.only_1080p = "true";
  return prepareRequest(
    `${PREPARE_PATH}/cancel`,
    projectPath,
    { method: "POST", signal },
    params,
  );
}
