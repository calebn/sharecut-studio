import type {
  VideoCameraPreflightResponse,
  VideoCameraRemoveResponse,
  VideoCameraSyncResponse,
  VideoCollectCountsResponse,
  VideoFolderDiscoveryResponse,
} from "../types/api.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { withAbortTimeout } from "../utils/abortTimeout";
import { apiFetch, HOST_KEY } from "./http";
import { HOST_PICKER_TIMEOUT_MS } from "./project";
import { parseStartedJob } from "./videoExport";

export type {
  VideoCameraPreflightResponse,
  VideoCameraSyncItemResponse,
  VideoCameraSyncResponse,
  VideoChapterGroupResponse,
  VideoCollectCountsResponse,
  VideoFolderDiscoveryResponse,
  VideoFolderPersonResponse,
  VideoPreflightFileResponse,
} from "../types/api.generated";

export type DiscoverVideoCameraFolderOptions = {
  readonly projectPath: string;
  readonly folderPath: string;
  readonly signal?: AbortSignal;
};

export type VideoStorageMode = "auto" | "reference" | "clone" | "copy";

export type StartCameraImportOptions = {
  readonly projectPath: string;
  readonly sourcePaths: readonly string[];
  /** The track of a new camera. */
  readonly followsTrackId?: string;
  /** Adds the files to this camera, which keeps its track and label. */
  readonly cameraId?: string;
  readonly label?: string | null;
  readonly storageMode: VideoStorageMode;
  /** Where the file starts in the recording; without it the sound tells. */
  readonly manualOffsetSec: number | null;
  readonly lipOffsetMs: number;
  readonly signal?: AbortSignal;
};

export type PlanVideoImportOptions = Pick<
  StartCameraImportOptions,
  "projectPath" | "sourcePaths" | "cameraId" | "signal"
> & {
  readonly storageMode?: VideoStorageMode;
  /** Those of the files whose sound is to make new people. */
  readonly newPeoplePaths?: readonly string[];
  /** Makes them all one person of this name; without it their files name them. */
  readonly newPersonLabel?: string;
};

export type RemoveVideoCameraOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  /** One file of the camera; without it the camera goes with all its files. */
  readonly mediaId?: string | null;
  readonly signal?: AbortSignal;
};

export type StartVideoRelinkOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly mediaId: string;
  /** Leave it out to go on with the changed file that is in the place of the imported one. */
  readonly searchRoots?: readonly string[];
  readonly signal?: AbortSignal;
};

export type StartFindMissingOptions = {
  readonly projectPath: string;
  readonly searchRoots: readonly string[];
  readonly signal?: AbortSignal;
};

export type StartVideoCollectOptions = {
  readonly projectPath: string;
  /** The plan the host confirmed; the run is refused when the copy would now differ. */
  readonly expectFiles: number;
  readonly expectBytes: number;
  readonly signal?: AbortSignal;
};

export type SyncVideoCamerasOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly mediaId?: string | null;
  readonly manualOffsetSec: number;
  readonly lipOffsetMs?: number;
  readonly signal?: AbortSignal;
};

export type StartVideoSyncOptions = {
  readonly projectPath: string;
  /** Leave both out for every camera. */
  readonly cameraId?: string | null;
  readonly mediaId?: string | null;
  /** Also measure files that are in sync; without it they are left as they are. */
  readonly remeasure?: boolean;
  readonly lipOffsetMs?: number;
  readonly signal?: AbortSignal;
};

/** The names of the cameras, or of files of one with several, by what came of them. */
export type CameraSoundSyncResult = {
  readonly synced: readonly string[];
  /** Their sound didn't tell, and their timecode did. */
  readonly by_timecode: readonly string[];
  /** Nothing confirms the place that their timecode gives, so the show doesn't use it yet. */
  readonly to_check: readonly string[];
  readonly not_heard: readonly string[];
  readonly missing: readonly string[];
  /** Someone changed these while they were listened to, so they stayed as they are. */
  readonly changed: readonly string[];
};

const DISCOVER_FOLDER_PATH = "/api/video/cameras/discover-folder";
const IMPORT_RUN_PATH = "/api/video/cameras/import/run";
const PREFLIGHT_PATH = "/api/video/cameras/preflight";
const CAMERAS_BASE = "/api/video/cameras";
const SYNC_PATH = "/api/video/cameras/sync";
const SYNC_RUN_PATH = "/api/video/cameras/sync/run";
const FIND_MISSING_PATH = "/api/video/cameras/relink/run";
const COLLECT_PATH = "/api/video/cameras/collect";
const COLLECT_RUN_PATH = "/api/video/cameras/collect/run";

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
    isTextOrMissing(item.refusal) &&
    isTextOrMissing(item.sound_note)
  );
}

function isValidPlannedPerson(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.label === "string" &&
    Array.isArray(item.files) &&
    item.files.every(isFiniteNum)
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
    typeof body.same_time === "boolean" &&
    isNumOrMissing(body.sound_bytes) &&
    (body.people === undefined ||
      (Array.isArray(body.people) && body.people.every(isValidPlannedPerson)))
  );
}

function isValidRemoveResponse(
  body: unknown,
): body is VideoCameraRemoveResponse {
  return (
    isRecord(body) &&
    typeof body.camera_id === "string" &&
    typeof body.label === "string" &&
    isStringArray(body.media_ids) &&
    typeof body.camera_removed === "boolean"
  );
}

const COLLECT_COUNTS = [
  "would_collect",
  "collected",
  "inside",
  "offline",
  "changed",
  "not_file",
  "no_space",
  "failed",
  "failures",
  "bytes_to_copy",
  "bytes_copied",
] as const satisfies readonly (keyof VideoCollectCountsResponse)[];

/** The counts of Collect media: its plan, or what its job copied. */
export function parseVideoCollectCounts(
  body: unknown,
): VideoCollectCountsResponse {
  if (
    !isRecord(body) ||
    !COLLECT_COUNTS.every((key) => typeof body[key] === "number")
  ) {
    throw new Error("The collect media response was unreadable.");
  }
  return body as unknown as VideoCollectCountsResponse;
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
    isStringArray(item.file_paths) &&
    Array.isArray(item.file_sizes) &&
    item.file_sizes.every(isFiniteNum)
  );
}

function isValidFolderPerson(item: unknown): boolean {
  return (
    isRecord(item) &&
    typeof item.speaker_label === "string" &&
    isStringArray(item.audio_paths) &&
    isStringArray(item.video_paths) &&
    Array.isArray(item.chapter_groups) &&
    item.chapter_groups.every(isValidChapterGroup) &&
    (item.suggested_track_id === undefined ||
      item.suggested_track_id === null ||
      typeof item.suggested_track_id === "string") &&
    isTextOrMissing(item.new_person_refusal)
  );
}

function isValidDiscoveryResponse(
  body: unknown,
): body is VideoFolderDiscoveryResponse {
  return (
    isRecord(body) &&
    typeof body.vendor === "string" &&
    VENDOR_KINDS.has(body.vendor) &&
    typeof body.folder === "string" &&
    Array.isArray(body.people) &&
    body.people.every(isValidFolderPerson) &&
    isStringArray(body.unmatched_paths) &&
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
        camera_id: options.cameraId || null,
        storage_mode: options.storageMode ?? "auto",
        new_people_paths: options.newPeoplePaths ?? [],
        new_person_label: options.newPersonLabel?.trim() || null,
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

/** What Collect media would copy into the project (`POST /api/video/cameras/collect`). */
export async function planVideoCollect(
  projectPath: string,
  signal?: AbortSignal,
): Promise<VideoCollectCountsResponse> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(COLLECT_PATH, projectPath) },
    { method: "POST", signal },
  );
  return parseVideoCollectCounts(await res.json());
}

/** Starts the copy as a job (`POST /api/video/cameras/collect/run`). */
export async function startVideoCollect(
  options: StartVideoCollectOptions,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(COLLECT_RUN_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        expect_files: options.expectFiles,
        expect_bytes: options.expectBytes,
      }),
      signal: options.signal,
    },
  );
  return parseStartedJob(await res.json(), "video_collect");
}

/**
 * Finds a camera file in *searchRoots*, or goes on with a changed one, as a job
 * (`POST /api/video/cameras/{id}/relink/run`).
 */
export async function startVideoRelink(
  options: StartVideoRelinkOptions,
): Promise<PipelineJobSnapshot> {
  const cameraId = requireNonEmpty(options.cameraId, "camera ID");
  const mediaId = requireNonEmpty(options.mediaId, "media ID");
  const searchRoots =
    options.searchRoots &&
    requirePathList(options.searchRoots, "search folder");

  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${CAMERAS_BASE}/${encodeURIComponent(cameraId)}/relink/run`,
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
  return parseStartedJob(await res.json(), "video_relink");
}

/** What came of looking for every missing camera file, a sentence each. */
export function parseFindMissing(body: unknown): readonly string[] {
  if (!isRecord(body) || !isStringArray(body.lines)) {
    throw new Error(
      "The answer about the missing camera files was unreadable.",
    );
  }
  return body.lines;
}

/** Finds every missing camera file in *searchRoots*, as one job (`POST /api/video/cameras/relink/run`). */
export async function startFindMissing(
  options: StartFindMissingOptions,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(FIND_MISSING_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        search_roots: requirePathList(options.searchRoots, "search folder"),
      }),
      signal: options.signal,
    },
  );
  return parseStartedJob(await res.json(), "video_relink");
}

/** Takes a camera, or one of its files, out of the project (`POST …/remove`). */
export async function removeVideoCamera(
  options: RemoveVideoCameraOptions,
): Promise<VideoCameraRemoveResponse> {
  const cameraId = requireNonEmpty(options.cameraId, "camera ID");
  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${CAMERAS_BASE}/${encodeURIComponent(cameraId)}/remove`,
        options.projectPath,
      ),
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ media_id: options.mediaId ?? null }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidRemoveResponse(body)) {
    throw new Error("The camera remove response was unreadable.");
  }
  return body;
}

/** What the job that listens to the cameras found. */
export function parseCameraSoundSync(body: unknown): CameraSoundSyncResult {
  if (
    !isRecord(body) ||
    !isStringArray(body.synced) ||
    !isStringArray(body.by_timecode) ||
    !isStringArray(body.to_check) ||
    !isStringArray(body.not_heard) ||
    !isStringArray(body.missing) ||
    !isStringArray(body.changed)
  ) {
    throw new Error("The camera sync response was unreadable.");
  }
  return {
    synced: body.synced,
    by_timecode: body.by_timecode,
    to_check: body.to_check,
    not_heard: body.not_heard,
    missing: body.missing,
    changed: body.changed,
  };
}

/**
 * Lines cameras up with the sound they follow by listening to their files, as a job
 * (`POST /api/video/cameras/sync/run`).
 */
export async function startVideoSync(
  options: StartVideoSyncOptions,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(SYNC_RUN_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        camera_id: options.cameraId ?? null,
        media_id: options.mediaId ?? null,
        remeasure: options.remeasure ?? false,
        lip_offset_ms: options.lipOffsetMs ?? 0,
      }),
      signal: options.signal,
    },
  );
  return parseStartedJob(await res.json(), "video_sync");
}

/** What came of the cameras of several people, and of lining them up. */
export type CamerasImportResult = CameraSoundSyncResult & {
  readonly imported: readonly string[];
  /** Those of them who came with a track, made from the sound of their files. */
  readonly new_people: readonly string[];
  /** Sentences on the sound that they came with, such as that it stops too early. */
  readonly sound_notes: readonly string[];
  /** Were in the show already. */
  readonly present: readonly string[];
  readonly refused: readonly {
    readonly label: string;
    readonly reason: string;
  }[];
  /** The cameras are in, and lining them up broke off. */
  readonly sync_failed: boolean;
};

export function parseCamerasImport(body: unknown): CamerasImportResult {
  if (
    !isRecord(body) ||
    !isStringArray(body.imported) ||
    !isStringArray(body.new_people) ||
    !isStringArray(body.sound_notes) ||
    !isStringArray(body.present) ||
    !Array.isArray(body.refused) ||
    typeof body.sync_failed !== "boolean"
  ) {
    throw new Error("The camera import response was unreadable.");
  }
  const refused = body.refused.map((row: unknown) => {
    if (
      !isRecord(row) ||
      typeof row.label !== "string" ||
      typeof row.reason !== "string"
    ) {
      throw new Error("The camera import response was unreadable.");
    }
    return { label: row.label, reason: row.reason };
  });
  return {
    ...parseCameraSoundSync(body),
    imported: body.imported,
    new_people: body.new_people,
    sound_notes: body.sound_notes,
    present: body.present,
    refused,
    sync_failed: body.sync_failed,
  };
}

/** What came of the import of one camera, and of lining it up. */
export type CameraImportResult = {
  /** What messages call the camera. */
  readonly name: string;
  readonly files: number;
  /** What its sound said, or null where nobody listened to it. */
  readonly sound: CameraSoundSyncResult | null;
  /** The camera is in, and lining it up broke off, or was cancelled. */
  readonly sync_failed: boolean;
  readonly sync_cancelled: boolean;
};

export function parseCameraImport(body: unknown): CameraImportResult {
  if (
    !isRecord(body) ||
    typeof body.name !== "string" ||
    !isFiniteNum(body.files) ||
    typeof body.sync_failed !== "boolean" ||
    typeof body.sync_cancelled !== "boolean"
  ) {
    throw new Error("The camera import response was unreadable.");
  }
  return {
    name: body.name,
    files: body.files,
    sound: body.sound === null ? null : parseCameraSoundSync(body.sound),
    sync_failed: body.sync_failed,
    sync_cancelled: body.sync_cancelled,
  };
}

export type StartVideoImportOptions = {
  readonly projectPath: string;
  readonly cameras: readonly {
    readonly sourcePaths: readonly string[];
    readonly label: string;
    /** Null makes a new person, with a track from the sound of the files. */
    readonly followsTrackId: string | null;
  }[];
  readonly storageMode: VideoStorageMode;
  readonly lipOffsetMs: number;
  readonly signal?: AbortSignal;
};

type ImportSettings = Pick<
  StartVideoImportOptions,
  "projectPath" | "storageMode" | "lipOffsetMs" | "signal"
>;

async function startImport(
  { projectPath, storageMode, lipOffsetMs, signal }: ImportSettings,
  what: Record<string, unknown>,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(IMPORT_RUN_PATH, projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...what,
        storage_mode: storageMode,
        lip_offset_ms: lipOffsetMs,
      }),
      signal,
    },
  );
  return parseStartedJob(await res.json(), "video_import");
}

/**
 * Imports a camera for each person and lines them up by sound, as a job
 * (`POST /api/video/cameras/import/run`).
 */
export function startVideoImport(
  options: StartVideoImportOptions,
): Promise<PipelineJobSnapshot> {
  return startImport(options, {
    cameras: options.cameras.map((camera) => ({
      source_paths: camera.sourcePaths,
      label: camera.label,
      follows_track_id: camera.followsTrackId,
    })),
  });
}

/** Imports the files of one camera, by the same route and as the same kind of job. */
export async function startCameraImport(
  options: StartCameraImportOptions,
): Promise<PipelineJobSnapshot> {
  return startImport(options, {
    camera: {
      source_paths: requirePathList(options.sourcePaths, "camera source"),
      ...(options.cameraId
        ? { camera_id: options.cameraId }
        : {
            follows_track_id: requireNonEmpty(
              options.followsTrackId ?? "",
              "track ID",
            ),
            label: options.label?.trim() || null,
          }),
      manual_offset_sec: options.manualOffsetSec,
    },
  });
}

/** Puts one camera file at an offset that was typed (`POST /api/video/cameras/sync`). */
export async function syncVideoCameras(
  options: SyncVideoCamerasOptions,
): Promise<VideoCameraSyncResponse> {
  if (!isFiniteNum(options.manualOffsetSec)) {
    throw new Error("Manual offset seconds must be a finite number.");
  }
  const lipOffsetMs = options.lipOffsetMs ?? 0;
  if (!isFiniteNum(lipOffsetMs)) {
    throw new Error("Lip-sync offset must be a finite number.");
  }

  const payload: Record<string, unknown> = {
    camera_id: options.cameraId,
    lip_offset_ms: lipOffsetMs,
    manual_offset_sec: options.manualOffsetSec,
  };
  if (options.mediaId !== undefined) {
    payload.media_id =
      options.mediaId === null ? null : options.mediaId.trim() || null;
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

export type VideoPickResult =
  | { readonly paths: readonly string[] }
  | { readonly cancelled: true }
  | { readonly unavailable: true };

/**
 * Asks for camera files, or one folder, in the file window of the computer that runs
 * the Studio (`POST /api/video/cameras/pick`). Nothing is opened or changed.
 */
export function pickVideoPaths(
  what: "files" | "folder",
): Promise<VideoPickResult> {
  return withAbortTimeout<VideoPickResult>(
    HOST_PICKER_TIMEOUT_MS,
    "The file window did not answer.",
    async (signal) => {
      const res = await apiFetch(
        HOST_KEY,
        { host: "/api/video/cameras/pick" },
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ what }),
          signal,
        },
      );
      const body: unknown = await res.json();
      if (isRecord(body)) {
        if (body.unavailable === true) return { unavailable: true };
        if (body.cancelled === true) return { cancelled: true };
        if (isStringArray(body.paths) && body.paths.length > 0) {
          return { paths: body.paths };
        }
      }
      throw new Error("The file window's answer was unreadable.");
    },
  );
}
