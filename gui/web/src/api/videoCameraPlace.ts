import type {
  VideoCameraProposedPlaceResponse,
  VideoCameraSyncResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";
import { isFiniteNum, isRecord, withProjectPath } from "./videoIngest";

export type {
  VideoCameraSyncItemResponse,
  VideoCameraSyncResponse,
} from "../types/api.generated";

const SYNC_PATH = "/api/video/cameras/sync";
const SYNC_TIMECODE_PATH = "/api/video/cameras/sync/timecode";

export type SyncVideoCamerasOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly mediaId?: string | null;
  readonly manualOffsetSec: number;
  readonly lipOffsetMs?: number;
  readonly signal?: AbortSignal;
};

export type TakeProposedPlaceOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly mediaId: string;
  /** What the row of the file showed. */
  readonly place: VideoCameraProposedPlaceResponse;
  readonly signal?: AbortSignal;
};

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

function isValidSyncResponse(body: unknown): body is VideoCameraSyncResponse {
  return (
    isRecord(body) &&
    Array.isArray(body.results) &&
    body.results.every(isValidSyncItem)
  );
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

  return postSync(SYNC_PATH, payload, options);
}

/**
 * Takes the place that its timecode suggests for a file, as its row showed it
 * (`POST /api/video/cameras/sync/timecode`). The host refuses one that is out of date.
 */
export async function takeProposedPlace(
  options: TakeProposedPlaceOptions,
): Promise<VideoCameraSyncResponse> {
  const { cameraId, mediaId, place } = options;
  const payload = { camera_id: cameraId, media_id: mediaId, ...place };
  return postSync(SYNC_TIMECODE_PATH, payload, options);
}

async function postSync(
  path: string,
  payload: Readonly<Record<string, unknown>>,
  {
    projectPath,
    signal,
  }: Pick<SyncVideoCamerasOptions, "projectPath" | "signal">,
): Promise<VideoCameraSyncResponse> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(path, projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidSyncResponse(body)) {
    throw new Error("The camera sync response was unreadable.");
  }
  return body;
}
