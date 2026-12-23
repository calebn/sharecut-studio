import type {
  VideoCameraImportResponse,
  VideoCameraPreflightResponse,
  VideoCameraRelinkResponse,
  VideoCameraSyncResponse,
  VideoCollectResponse,
  VideoFolderDiscoveryResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  VideoCameraImportResponse,
  VideoCameraPreflightResponse,
  VideoCameraRelinkResponse,
  VideoCameraSyncItemResponse,
  VideoCameraSyncResponse,
  VideoChapterGroupResponse,
  VideoCollectItemResponse,
  VideoCollectResponse,
  VideoFolderDiscoveryResponse,
  VideoFolderPersonResponse,
  VideoImportedMediaResponse,
  VideoPreflightFileResponse,
} from "../types/api.generated";

export type DiscoverVideoCameraFolderOptions = {
  readonly projectPath: string;
  readonly folderPath: string;
  readonly signal?: AbortSignal;
};

export type VideoStorageMode = "auto" | "reference" | "clone" | "copy";

export type ImportVideoCamerasOptions = {
  readonly projectPath: string;
  readonly sourcePaths: readonly string[];
  readonly followsTrackId: string;
  readonly label?: string | null;
  readonly storageMode?: VideoStorageMode;
  readonly manualOffsetSec?: number | null;
  readonly lipOffsetMs?: number;
  readonly signal?: AbortSignal;
};

export type PlanVideoImportOptions = Pick<
  ImportVideoCamerasOptions,
  "projectPath" | "sourcePaths" | "storageMode" | "signal"
>;

export type RelinkVideoCameraOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly mediaId: string;
  readonly searchRoots: readonly string[];
  readonly signal?: AbortSignal;
};

export type CollectVideoMediaOptions = {
  readonly projectPath: string;
  /** False plans the copy and changes nothing. */
  readonly apply: boolean;
  /** The plan the host confirmed; the server refuses an apply that would now differ. */
  readonly expectFiles?: number;
  readonly expectBytes?: number;
  readonly signal?: AbortSignal;
};

export type SyncVideoCamerasOptions = {
  readonly projectPath: string;
  readonly cameraId?: string | null;
  readonly mediaId?: string | null;
  readonly manualOffsetSec?: number | null;
  readonly lipOffsetMs?: number;
  readonly signal?: AbortSignal;
};

const DISCOVER_FOLDER_PATH = "/api/video/cameras/discover-folder";
const IMPORT_PATH = "/api/video/cameras/import";
const PREFLIGHT_PATH = "/api/video/cameras/preflight";
const CAMERAS_BASE = "/api/video/cameras";
const SYNC_PATH = "/api/video/cameras/sync";
const COLLECT_PATH = "/api/video/cameras/collect";

const COLLECT_STATUSES = new Set([
  "would_collect",
  "collected",
  "inside",
  "offline",
  "changed",
  "not_file",
  "no_space",
  "failed",
]);

const STORAGE_MODES = new Set<string>(["auto", "reference", "clone", "copy"]);
const VENDOR_KINDS = new Set<string>([
  "riverside",
  "zoom",
  "squadcast",
  "zencastr",
  "unknown",
]);
const CAMERA_FAMILIES = new Set<string>(["gopro", "chapter_suffix", "single"]);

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

function requirePathList(paths: readonly string[], label: string): string[] {
  const clean = paths.map((p) => p.trim()).filter((p) => p.length > 0);
  if (clean.length === 0) {
    throw new Error(`At least one ${label} is required.`);
  }
  return clean;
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

function isValidImportedMedia(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.media_id === "string" &&
    typeof item.source_id === "string" &&
    typeof item.path === "string" &&
    typeof item.kind === "string" &&
    typeof item.storage_mode === "string" &&
    typeof item.quick_fp === "string" &&
    typeof item.sha256 === "string" &&
    isFiniteNum(item.size_bytes) &&
    typeof item.sync_method === "string" &&
    isFiniteNum(item.sync_confidence) &&
    typeof item.synced === "boolean"
  );
}

function isValidImportResponse(
  body: unknown,
): body is VideoCameraImportResponse {
  return (
    isRecord(body) &&
    typeof body.camera_id === "string" &&
    body.camera_id.trim().length > 0 &&
    typeof body.label === "string" &&
    typeof body.follows_track_id === "string" &&
    typeof body.lead_source_id === "string" &&
    Array.isArray(body.media) &&
    body.media.every(isValidImportedMedia) &&
    Array.isArray(body.warnings) &&
    body.warnings.every((w) => typeof w === "string")
  );
}

function isNumOrMissing(value: unknown): boolean {
  return value === undefined || value === null || isFiniteNum(value);
}

function isTextOrMissing(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function isValidPreflightFile(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.path === "string" &&
    isFiniteNum(item.size_bytes) &&
    isNumOrMissing(item.duration_sec) &&
    isNumOrMissing(item.display_width) &&
    isNumOrMissing(item.display_height) &&
    isTextOrMissing(item.codec) &&
    isTextOrMissing(item.storage_mode) &&
    isTextOrMissing(item.refusal)
  );
}

function isValidPreflightResponse(
  body: unknown,
): body is VideoCameraPreflightResponse {
  return (
    isRecord(body) &&
    typeof body.ready === "boolean" &&
    Array.isArray(body.files) &&
    body.files.every(isValidPreflightFile) &&
    isFiniteNum(body.source_bytes) &&
    isFiniteNum(body.copy_bytes) &&
    isFiniteNum(body.preview_bytes) &&
    isNumOrMissing(body.free_bytes) &&
    isTextOrMissing(body.problem)
  );
}

function isValidRelinkResponse(
  body: unknown,
): body is VideoCameraRelinkResponse {
  return (
    isRecord(body) &&
    typeof body.camera_id === "string" &&
    body.camera_id.trim().length > 0 &&
    typeof body.media_id === "string" &&
    body.media_id.trim().length > 0 &&
    typeof body.source_id === "string" &&
    typeof body.previous_path === "string" &&
    typeof body.path === "string" &&
    typeof body.verified_by === "string"
  );
}

function isValidCollectItem(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.path === "string" &&
    typeof item.status === "string" &&
    COLLECT_STATUSES.has(item.status) &&
    (item.dest === undefined ||
      item.dest === null ||
      typeof item.dest === "string") &&
    typeof item.bytes === "number" &&
    (item.error === undefined ||
      item.error === null ||
      typeof item.error === "string")
  );
}

function isValidCollectResponse(body: unknown): body is VideoCollectResponse {
  return (
    isRecord(body) &&
    typeof body.apply === "boolean" &&
    typeof body.would_collect === "number" &&
    typeof body.collected === "number" &&
    typeof body.inside === "number" &&
    typeof body.offline === "number" &&
    typeof body.failures === "number" &&
    typeof body.bytes_to_copy === "number" &&
    typeof body.bytes_copied === "number" &&
    Array.isArray(body.items) &&
    body.items.every(isValidCollectItem)
  );
}

function isValidSyncItem(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.camera_id === "string" &&
    typeof item.media_id === "string" &&
    typeof item.lead_source_id === "string" &&
    typeof item.method === "string" &&
    isFiniteNum(item.confidence) &&
    isFiniteNum(item.offset_sec) &&
    typeof item.synced === "boolean" &&
    typeof item.detail === "string"
  );
}

function isStringArray(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function isValidChapterGroup(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.group_key === "string" &&
    typeof item.camera_family === "string" &&
    CAMERA_FAMILIES.has(item.camera_family) &&
    isStringArray(item.file_relpaths)
  );
}

function isValidFolderPerson(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.speaker_label === "string" &&
    isStringArray(item.audio_relpaths) &&
    isStringArray(item.video_relpaths) &&
    Array.isArray(item.chapter_groups) &&
    item.chapter_groups.every(isValidChapterGroup) &&
    (item.suggested_track_id === undefined ||
      item.suggested_track_id === null ||
      typeof item.suggested_track_id === "string")
  );
}

function isValidDiscoveryResponse(
  body: unknown,
): body is VideoFolderDiscoveryResponse {
  return (
    isRecord(body) &&
    typeof body.vendor === "string" &&
    VENDOR_KINDS.has(body.vendor) &&
    typeof body.folder_relpath === "string" &&
    Array.isArray(body.people) &&
    body.people.every(isValidFolderPerson) &&
    isStringArray(body.unmatched_relpaths) &&
    isFiniteNum(body.scanned_files) &&
    body.scanned_files >= 0 &&
    (body.truncated === undefined || typeof body.truncated === "boolean")
  );
}

function isValidSyncResponse(body: unknown): body is VideoCameraSyncResponse {
  return (
    isRecord(body) &&
    Array.isArray(body.results) &&
    body.results.every(isValidSyncItem)
  );
}

/** What importing these files would do (`POST /api/video/cameras/preflight`). Changes nothing. */
export async function planVideoImport(
  options: PlanVideoImportOptions,
): Promise<VideoCameraPreflightResponse> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(PREFLIGHT_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_paths: requirePathList(options.sourcePaths, "camera source"),
        storage_mode: options.storageMode ?? "auto",
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidPreflightResponse(body)) {
    throw new Error("The camera check was unreadable.");
  }
  return body;
}

/** Import video camera files into the active episode (`POST /api/video/cameras/import`). */
export async function importVideoCameras(
  options: ImportVideoCamerasOptions,
): Promise<VideoCameraImportResponse> {
  const sourcePaths = requirePathList(options.sourcePaths, "camera source");
  const followsTrackId = requireNonEmpty(options.followsTrackId, "track ID");
  const storageMode = options.storageMode ?? "auto";
  if (!STORAGE_MODES.has(storageMode)) {
    throw new Error("Storage mode must be auto, reference, clone, or copy.");
  }
  if (
    options.manualOffsetSec !== undefined &&
    options.manualOffsetSec !== null &&
    !isFiniteNum(options.manualOffsetSec)
  ) {
    throw new Error("Manual offset seconds must be a finite number.");
  }
  const lipOffsetMs = options.lipOffsetMs ?? 0;
  if (!isFiniteNum(lipOffsetMs)) {
    throw new Error("Lip-sync offset must be a finite number.");
  }

  const payload: Record<string, unknown> = {
    source_paths: sourcePaths,
    follows_track_id: followsTrackId,
    storage_mode: storageMode,
    lip_offset_ms: lipOffsetMs,
  };
  if (options.label !== undefined) {
    payload.label =
      options.label === null ? null : options.label.trim() || null;
  }
  if (options.manualOffsetSec !== undefined) {
    payload.manual_offset_sec = options.manualOffsetSec;
  }

  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(IMPORT_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidImportResponse(body)) {
    throw new Error("The camera import response was unreadable.");
  }
  return body;
}

/**
 * Collect media (`POST /api/video/cameras/collect`): copy camera files kept in place
 * into the project. With `apply: false` it only plans the copy.
 */
export async function collectVideoMedia(
  options: CollectVideoMediaOptions,
): Promise<VideoCollectResponse> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(COLLECT_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        apply: options.apply,
        ...(options.expectFiles !== undefined
          ? { expect_files: options.expectFiles }
          : {}),
        ...(options.expectBytes !== undefined
          ? { expect_bytes: options.expectBytes }
          : {}),
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidCollectResponse(body)) {
    throw new Error("The collect media response was unreadable.");
  }
  return body;
}

/** Relink missing camera media inside search roots (`POST /api/video/cameras/{id}/relink`). */
export async function relinkVideoCamera(
  options: RelinkVideoCameraOptions,
): Promise<VideoCameraRelinkResponse> {
  const cameraId = requireNonEmpty(options.cameraId, "camera ID");
  const mediaId = requireNonEmpty(options.mediaId, "media ID");
  const searchRoots = requirePathList(options.searchRoots, "search folder");

  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${CAMERAS_BASE}/${encodeURIComponent(cameraId)}/relink`,
        options.projectPath,
      ),
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        media_id: mediaId,
        search_roots: searchRoots,
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidRelinkResponse(body)) {
    throw new Error("The camera relink response was unreadable.");
  }
  return body;
}

/** Sync all cameras or one camera/media target (`POST /api/video/cameras/sync`). */
export async function syncVideoCameras(
  options: SyncVideoCamerasOptions,
): Promise<VideoCameraSyncResponse> {
  if (
    options.manualOffsetSec !== undefined &&
    options.manualOffsetSec !== null &&
    !isFiniteNum(options.manualOffsetSec)
  ) {
    throw new Error("Manual offset seconds must be a finite number.");
  }
  const lipOffsetMs = options.lipOffsetMs ?? 0;
  if (!isFiniteNum(lipOffsetMs)) {
    throw new Error("Lip-sync offset must be a finite number.");
  }

  const payload: Record<string, unknown> = {
    lip_offset_ms: lipOffsetMs,
  };
  if (options.cameraId !== undefined) {
    payload.camera_id =
      options.cameraId === null ? null : options.cameraId.trim() || null;
  }
  if (options.mediaId !== undefined) {
    payload.media_id =
      options.mediaId === null ? null : options.mediaId.trim() || null;
  }
  if (options.manualOffsetSec !== undefined) {
    payload.manual_offset_sec = options.manualOffsetSec;
  }

  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(SYNC_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidSyncResponse(body)) {
    throw new Error("The camera sync response was unreadable.");
  }
  return body;
}

/** Discover speaker cameras and chapter groups inside a workspace folder (`POST /api/video/cameras/discover-folder`). */
export async function discoverVideoCameraFolder(
  options: DiscoverVideoCameraFolderOptions,
): Promise<VideoFolderDiscoveryResponse> {
  const folderPath = requireNonEmpty(options.folderPath, "folder path");
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(DISCOVER_FOLDER_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folder_path: folderPath }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidDiscoveryResponse(body)) {
    throw new Error("The camera folder discovery response was unreadable.");
  }
  return body;
}
