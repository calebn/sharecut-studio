import type { DocumentSnapshot } from "../document/projectPatch";
import { isFrozenReviewKey, rememberFrozenReview } from "../frozenReview";
import { isShareProjectKey, shareProjectKey } from "../shareMode";
import { rememberGuestLiveApproval } from "../state/liveApprovalSync";
import {
  normalizeGuestReviewPicture,
  rememberGuestReviewPicture,
} from "../state/reviewPictureSync";
import type {
  CutOff,
  GuestLiveApprovalResponse,
  GuestReviewPictureResponse,
} from "../types/api.generated";
import type { ProjectMeta } from "../types/pipeline";
import type { HistoryDiff } from "../types/project";
import type { GuestReviewPicturePayload } from "../types/reviewPicture";
import { withAbortTimeout } from "../utils/abortTimeout";
import { ApiError } from "../utils/apiError";
import { pause } from "../utils/pause";
import {
  isSharingPausedKey,
  onSharingPausedChange,
  rememberSharingPaused,
} from "../utils/pausedShares";
import { downloadName } from "./downloadName";
import { apiFetch, HOST_KEY } from "./http";

export {
  isFrozenReviewKey,
  isSharingPausedKey,
  onSharingPausedChange,
  rememberFrozenReview,
  rememberSharingPaused,
};

const bootstrapVersionIds = new Map<string, string>();
/** The version id the review page loaded on, for telling a later change apart; null when the bootstrap read never succeeded. */
export function reviewVersionAtBootstrap(token: string): string | null {
  return bootstrapVersionIds.get(token) ?? null;
}

type ReviewBootstrap = {
  author?: string;
  capabilities: string[];
  guest_mode?: string;
  reads_transcript_words: boolean;
  video_enabled?: boolean;
  frozen_review_view?: boolean;
  sharing_paused?: boolean;
  paused_at?: string | null;
  meta: { name?: string };
  review_version?: { id?: string } | null;
  live_approval?: GuestLiveApprovalResponse | null;
  review_picture?:
    | GuestReviewPictureResponse
    | GuestReviewPicturePayload
    | null;
};

export async function loadReviewBootstrap(
  token: string,
  signal?: AbortSignal,
): Promise<ReviewBootstrap> {
  const res = await apiFetch(
    shareProjectKey(token),
    { guest: "/project" },
    { signal },
  );
  const body = (await res.json()) as ReviewBootstrap;
  const projectKey = shareProjectKey(token);
  const versionId = body.review_version?.id;
  if (versionId) bootstrapVersionIds.set(token, versionId);
  rememberFrozenReview(token, body.frozen_review_view);
  rememberSharingPaused(token, body.sharing_paused);
  if (body.live_approval !== undefined) {
    rememberGuestLiveApproval(
      `${projectKey}|${body.guest_mode ?? "view"}`,
      body.live_approval,
    );
  }
  rememberGuestReviewPicture(
    projectKey,
    normalizeGuestReviewPicture(body.review_picture),
  );
  return body;
}

/** What a review link plays: its version, whether it follows the latest, and any newer one a frozen link is missing. */
export type ReviewVersionStatus = {
  versionId: string | null;
  label: string | null;
  followsLatest: boolean;
  sharingPaused?: boolean;
  pausedAt?: string | null;
  newer: { id: string; label: string | null } | null;
};

export async function loadReviewVersionStatus(
  token: string,
  signal?: AbortSignal,
): Promise<ReviewVersionStatus> {
  const res = await apiFetch(
    shareProjectKey(token),
    { guest: "/project" },
    { signal },
  );
  const body = (await res.json()) as {
    review_version?: { id?: string; label?: string | null } | null;
    link_follows_latest?: boolean;
    frozen_review_view?: boolean;
    sharing_paused?: boolean;
    paused_at?: string | null;
    newer_version?: { id?: string; label?: string | null } | null;
    review_picture?:
      | GuestReviewPictureResponse
      | GuestReviewPicturePayload
      | null;
  };
  rememberFrozenReview(token, body.frozen_review_view);
  rememberSharingPaused(token, body.sharing_paused);
  if (body.review_picture !== undefined) {
    rememberGuestReviewPicture(
      shareProjectKey(token),
      normalizeGuestReviewPicture(body.review_picture),
    );
  }
  const newer = body.newer_version;
  return {
    versionId: body.review_version?.id ?? null,
    label: body.review_version?.label ?? null,
    followsLatest: body.link_follows_latest === true,
    sharingPaused: body.sharing_paused === true,
    pausedAt: body.paused_at ?? null,
    newer: newer?.id ? { id: newer.id, label: newer.label ?? null } : null,
  };
}

/**
 * The server answered, and what it sent is not a document the page can open.
 * A class of its own, so a failure screen can tell "the host did answer" from
 * "no answer" without reading the message.
 */
export class UnusableAnswerError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "UnusableAnswerError";
  }
}

export interface ProjectFileDownload {
  blob: Blob;
  filename: string;
}

export async function downloadProjectFile(
  projectPath: string,
  signal?: AbortSignal,
): Promise<ProjectFileDownload> {
  const res = await apiFetch(
    projectPath,
    { host: `/api/project/file?path=${encodeURIComponent(projectPath)}` },
    { signal },
  );
  return {
    blob: await res.blob(),
    filename: downloadName(res, "episode.zip"),
  };
}

export async function loadDocumentState(
  projectPath: string,
  phase: "shell" | "detail" | "full" = "shell",
  signal?: AbortSignal,
): Promise<DocumentSnapshot> {
  return withAbortTimeout(
    30_000,
    "The server didn't answer.",
    async (requestSignal) => {
      const query = `phase=${phase}`;
      const response = await apiFetch(
        projectPath,
        {
          host: `/api/document/state?path=${encodeURIComponent(projectPath)}&${query}`,
          guest: `/daw/document/state?${query}`,
        },
        { signal: requestSignal },
      );
      const value: unknown = await response.json();
      if (
        !value ||
        typeof value !== "object" ||
        !("server_seq" in value) ||
        !Number.isSafeInteger(value.server_seq) ||
        Number(value.server_seq) < 0
      )
        throw new UnusableAnswerError("Invalid document state");
      if (
        !("resync" in value && value.resync === true) &&
        (!("state_token" in value) ||
          typeof value.state_token !== "string" ||
          !/^[a-f0-9]{64}$/.test(value.state_token))
      )
        throw new UnusableAnswerError("Invalid document basis");
      return value as DocumentSnapshot;
    },
    signal,
  );
}

export async function loadProjectMeta(
  projectPath: string,
): Promise<ProjectMeta> {
  if (isShareProjectKey(projectPath)) {
    const res = await apiFetch(projectPath, { guest: "/daw/meta" });
    const data = (await res.json()) as {
      mtime_ns: number;
      size: number;
      server_seq?: number;
    };
    return {
      path: projectPath,
      mtime_ns: data.mtime_ns,
      size: data.size,
      server_seq: data.server_seq,
    };
  }
  const res = await apiFetch(projectPath, {
    host: `/api/project/meta?path=${encodeURIComponent(projectPath)}`,
  });
  return res.json() as Promise<ProjectMeta>;
}

export async function loadHistoryDiff(
  projectPath: string,
  fromIndex: number,
  toIndex: number,
): Promise<HistoryDiff> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("History diff is not available for shared guests");
  }
  const res = await apiFetch(projectPath, {
    host: `/api/history/diff?path=${encodeURIComponent(projectPath)}&from_index=${fromIndex}&to_index=${toIndex}`,
  });
  return res.json() as Promise<HistoryDiff>;
}
/** A blank `workspaceDir` lets the server pick `<workspace root>/<name>` and number it when taken. */
export async function createEpisodeProject(
  workspaceDir: string,
  name: string,
): Promise<{ project_path: string; name: string }> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/project/create" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workspace_dir: workspaceDir, name }),
    },
  );
  return res.json() as Promise<{ project_path: string; name: string }>;
}

/** *replaces* is where this episode was before its folder moved: its share links come along. */
export async function openEpisodeProject(
  path: string,
  replaces?: string,
): Promise<{ project_path: string; name: string }> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/project/open" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, replaces }),
    },
  );
  return res.json() as Promise<{ project_path: string; name: string }>;
}

export type RecentProject = {
  /** Absolute path of episode.sharecut. */
  path: string;
  name: string;
  opened_at: string;
  /** The project file's mtime; null when the file is gone. */
  edited_at: string | null;
  duration_sec: number | null;
  stage: "record" | "prepare" | "review" | "edit" | "deliver";
  /** `state` is a status-pill state; the Home adapter checks it. */
  chip: { text: string; state: string };
  /** Whole-episode peaks, 0 to 1; empty until the episode's waveforms are ready. */
  peaks: number[];
  folder_missing: boolean;
};

export async function listRecentProjects(
  signal?: AbortSignal,
): Promise<RecentProject[]> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/projects/recent" },
    { signal },
  );
  const body = (await res.json()) as { projects: RecentProject[] };
  return body.projects;
}

/** Drops one entry from the recent list; the episode itself is untouched. */
export async function forgetRecentProject(path: string): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: `/api/projects/recent?path=${encodeURIComponent(path)}` },
    { method: "DELETE" },
  );
}

/** Shows the episode's folder in this computer's file manager. */
export async function revealRecentProject(path: string): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: "/api/projects/recent/reveal" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    },
  );
}

/** Shows the open episode's project file in this computer's file manager (Settings' "Saved in"). */
export async function revealProject(path: string): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: "/api/project/reveal" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    },
  );
}

/** Another project file in the episode's folder, such as a synced folder's conflicted copy. */
export interface OtherVersion {
  name: string;
  saved_at: string;
}

export async function loadOtherVersions(
  path: string,
  signal?: AbortSignal,
): Promise<OtherVersion[]> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/project/other-versions?path=${encodeURIComponent(path)}` },
    { signal },
  );
  return (await res.json()) as OtherVersion[];
}

export type DamagedFile = { restorable_at: string | null };
type RestoredFile = { made_at: string; kept_as: string; needs_sync: boolean };

/** When the history step was made that a damaged project file can go back to. */
export async function loadDamagedFile(
  path: string,
  signal?: AbortSignal,
): Promise<DamagedFile> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/project/damaged-file?path=${encodeURIComponent(path)}` },
    { signal },
  );
  return (await res.json()) as DamagedFile;
}

/** Writes a damaged project file again from its history; the damaged one stays in the folder. */
export async function restoreDamagedFile(path: string): Promise<RestoredFile> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/project/restore-file" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    },
  );
  return (await res.json()) as RestoredFile;
}

/** Copies the episode into a new "<name> copy" folder; the copy joins the recent list. */
export async function duplicateRecentProject(
  path: string,
): Promise<{ project_path: string; name: string }> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/projects/recent/duplicate" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    },
  );
  return res.json() as Promise<{ project_path: string; name: string }>;
}

export async function closeEpisodeProject(signal?: AbortSignal): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: "/api/project/close" },
    {
      method: "POST",
      signal,
    },
  );
}

export type PickFolderResult =
  | { folder: string }
  | { cancelled: true }
  | { unavailable: true; detail?: string };

// Allow the native chooser's ten-minute deadline and time for its reply.
export const HOST_PICKER_TIMEOUT_MS = 610_000;

/** Asks the host's OS for a folder; nothing is opened or changed. */
export function pickFolder(): Promise<PickFolderResult> {
  return withAbortTimeout<PickFolderResult>(
    HOST_PICKER_TIMEOUT_MS,
    "The folder picker did not answer.",
    async (signal) => {
      const res = await apiFetch(
        HOST_KEY,
        { host: "/api/project/pick-folder" },
        { method: "POST", signal },
      );
      const body = (await res.json()) as Record<string, unknown>;
      if (body.unavailable === true) {
        return {
          unavailable: true,
          detail: typeof body.detail === "string" ? body.detail : undefined,
        };
      }
      if (typeof body.folder === "string" && body.folder.trim()) {
        return { folder: body.folder };
      }
      if (body.cancelled === true) return { cancelled: true };
      throw new Error("Unexpected pick-folder response");
    },
  );
}

/**
 * Moves the open episode's whole folder into `destParent` (same drive). The
 * caller reloads at the returned project path. `clientId` is this window's
 * own session id, so its presence does not count as "someone else".
 */
export type MoveProjectResult = { project_path: string; previous_path: string };

export async function moveProject(
  path: string,
  destParent: string,
  clientId: string | null,
): Promise<MoveProjectResult> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/project/move" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path,
        dest_parent: destParent,
        ...(clientId ? { client_id: clientId } : {}),
      }),
    },
  );
  return res.json();
}

export type PickEpisodeProjectResult =
  | { project_path: string }
  | { cancelled: true; detail?: string }
  | { unavailable: true; detail?: string };

export async function pickEpisodeProject(): Promise<PickEpisodeProjectResult> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/project/pick" },
    {
      method: "POST",
    },
  );
  const body = (await res.json()) as Record<string, unknown>;
  if (body.unavailable === true) {
    return {
      unavailable: true,
      detail: typeof body.detail === "string" ? body.detail : undefined,
    };
  }
  if (body.cancelled === true) {
    return {
      cancelled: true,
      detail: typeof body.detail === "string" ? body.detail : undefined,
    };
  }
  if (typeof body.project_path === "string" && body.project_path.trim()) {
    return { project_path: body.project_path };
  }
  throw new Error("Unexpected pick response");
}

export type MediaUploadResult = {
  complete: boolean;
  rel_path?: string;
  stage_id?: string;
  filename?: string;
  upload_id?: string;
  bytes?: number;
  duration_sec?: number;
  cut_off?: CutOff | null;
  /** Its two sides canceled each other out, so the host kept one. */
  one_side?: boolean;
  sample_rate?: number | null;
  channels?: number | null;
  chunks_received?: number;
  total_chunks?: number;
};

export type UploadMediaOptions = {
  onProgress?: (fraction: number) => void;
  signal?: AbortSignal;
  stageOnly?: boolean;
  batchId?: string;
};

const MEDIA_CHUNK_BYTES = 3 * 1024 * 1024;

/** Sends a chunk, waiting for as long as the host asks a fast sender to. */
async function atTheHostsPace<T>(
  send: () => Promise<T>,
  signal: AbortSignal | undefined,
): Promise<T> {
  for (;;) {
    try {
      return await send();
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 429) throw err;
      await pause((err.retryAfterSec ?? 1) * 1000, signal);
      if (signal?.aborted)
        throw new DOMException("Upload aborted", "AbortError");
    }
  }
}

export async function uploadMediaFile(
  projectPath: string,
  file: File,
  onProgressOrOptions?: ((fraction: number) => void) | UploadMediaOptions,
): Promise<MediaUploadResult> {
  const opts: UploadMediaOptions =
    typeof onProgressOrOptions === "function"
      ? { onProgress: onProgressOrOptions }
      : (onProgressOrOptions ?? {});
  const totalChunks = Math.max(1, Math.ceil(file.size / MEDIA_CHUNK_BYTES));
  let uploadId: string | undefined;
  let last: MediaUploadResult = { complete: false };

  for (let i = 0; i < totalChunks; i++) {
    if (opts.signal?.aborted) {
      throw new DOMException("Upload aborted", "AbortError");
    }
    const start = i * MEDIA_CHUNK_BYTES;
    const end = Math.min(file.size, start + MEDIA_CHUNK_BYTES);
    const chunk = file.slice(start, end);
    const params = new URLSearchParams({
      filename: file.name,
      chunk_index: String(i),
      total_chunks: String(totalChunks),
    });
    if (uploadId) {
      params.set("upload_id", uploadId);
    }
    if (opts.stageOnly) {
      params.set("stage_only", "true");
      if (opts.batchId) {
        params.set("batch_id", opts.batchId);
      }
    }

    const hostParams = new URLSearchParams(params);
    hostParams.set("path", projectPath);
    const send = () =>
      apiFetch(
        projectPath,
        {
          host: `/api/media/upload?${hostParams}`,
          guest: `/daw/media/upload?${params}`,
        },
        {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: chunk,
          signal: opts.signal,
        },
      );
    const res = await atTheHostsPace(send, opts.signal);
    last = (await res.json()) as MediaUploadResult;
    if (last.upload_id) {
      uploadId = String(last.upload_id);
    }
    opts.onProgress?.((i + 1) / totalChunks);
  }
  if (opts.stageOnly) {
    if (!last.complete || !last.stage_id) {
      throw new Error("upload did not complete");
    }
  } else if (!last.complete || !last.rel_path) {
    throw new Error("upload did not complete");
  }
  return last;
}
