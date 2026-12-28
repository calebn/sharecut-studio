import { withSessionTokenQuery } from "../sessionAuth";
import type { SegmentUpdatePreviewResponse } from "../types/api.generated";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { HistoryEntryId } from "../types/project";
import type {
  SegmentSaveRequest as GeneratedSaveRequest,
  TrackRole,
} from "../types/project.generated";
import { ApiError, SEGMENT_TIMELINE_CHANGED_CODE } from "../utils/apiError";
import { cancelStaged, commitStaged, stageBundle } from "./bundleImport";
import { replyHistoryHead, submitDocumentCommand } from "./documentEdits";
import { apiFetch, HOST_KEY } from "./http";

export type SegmentKind = "intro" | "outro" | "sponsor" | "sting" | "other";

export interface SegmentClipRow {
  audio: string;
  offset_sec: number;
  duration_sec: number;
  [key: string]: unknown;
}

/** One library segment: its newest version and every version number. */
export interface SegmentRow {
  id: string;
  name: string;
  kind: SegmentKind;
  version: number;
  versions: number[];
  clips: SegmentClipRow[];
  role?: TrackRole | null;
  duck_under_dialogue?: boolean;
  [key: string]: unknown;
}

/** A segment whose newest version could not be read; listed rather than hidden. */
export interface DamagedSegmentRow {
  id: string;
  version: number;
  damaged: true;
  problem: string;
  code: string;
}

export type SegmentListRow = SegmentRow | DamagedSegmentRow;

export type SegmentSaveRequest = Omit<GeneratedSaveRequest, "kind"> & {
  kind?: SegmentKind | null;
};

export interface SegmentSaveResult {
  status: "added" | "new_version" | "unchanged";
  id: string;
  version: number;
}

export type SegmentImportOutcome = "added" | "unchanged" | "new_version";

/** A checked upload that waits for Add: what it is and what adding it would do. */
export interface SegmentImportPreview {
  token: string;
  name: string;
  kind: SegmentKind;
  duration_sec: number;
  clip_count: number;
  outcome: SegmentImportOutcome;
  version: number;
  existing_id: string | null;
}

export interface SegmentFileDownload {
  blob: Blob;
  filename: string;
}

export type SegmentDriftState =
  "current" | "newer" | "changed" | "missing" | "damaged";

export interface SegmentDriftRow {
  ref: { segment_id: string; version: number; content_sha256: string };
  state: SegmentDriftState;
  library_version: number | null;
  clips: string[];
  code?: string;
  problem?: string;
}

export const SEGMENT_INSERT_REFUSALS = [
  "segment_unknown",
  "segment_version_invalid",
  "segment_unreadable",
  "segment_busy",
  "segment_hash_mismatch",
  "segment_media_invalid",
  "segment_write_failed",
  "segment_position_out_of_range",
  "segment_placement_unsupported",
  "segment_placement_invalid",
  SEGMENT_TIMELINE_CHANGED_CODE,
] as const;

export type SegmentInsertRefusal = (typeof SEGMENT_INSERT_REFUSALS)[number];

export const SEGMENT_SAVE_REFUSALS = [
  "segment_clip_too_short",
  "segment_render_unsupported",
  "segment_busy",
  "segment_write_failed",
  "segment_invalid",
  "segment_name_invalid",
  "segment_selection_empty",
] as const;

export type SegmentSaveRefusal = (typeof SEGMENT_SAVE_REFUSALS)[number];

export type SegmentInsertAt = "start" | "end" | number;

export type SegmentPlacement = "ripple" | "own_lane";

export interface SegmentInsertRequest {
  segment_id: string;
  at: SegmentInsertAt;
  version?: number;
  placement?: SegmentPlacement;
  expected_revision?: string;
}

export interface SegmentInsertApplied {
  operation: "insert_segment";
  affected_tracks: string[];
  clip_count: number;
  timeline_duration_sec: number | null;
  segment_id: string;
  segment_version: number;
  at: number;
  duration_sec: number;
  tracks: Record<string, string>;
  placement?: SegmentPlacement;
  chapter_skipped?: string;
  chapter_added?: string;
}

export const SEGMENT_INSERT_APPLIED_KEYS = [
  "operation",
  "affected_tracks",
  "clip_count",
  "timeline_duration_sec",
  "segment_id",
  "segment_version",
  "at",
  "duration_sec",
  "tracks",
  "placement",
  "chapter_skipped",
  "chapter_added",
] as const satisfies readonly (keyof SegmentInsertApplied)[];

export type SegmentInsertOutcome =
  | {
      queued: false;
      applied: SegmentInsertApplied;
      historyHead: HistoryEntryId | null;
    }
  | { queued: true; historyHead: null };

export interface SegmentChapterMove {
  title: string;
  from: number;
  to: number;
}

export interface SegmentCommentMove {
  id: string;
  from: number;
  to: number;
}

export interface SegmentInsertPreview {
  dry_run: true;
  segment_id: string;
  segment_version: number;
  at: number;
  duration_sec: number;
  timeline_duration_before_sec: number;
  timeline_duration_after_sec: number;
  clips_moved: number;
  clips_added: number;
  clips_from_segment: number;
  chapters_moved: SegmentChapterMove[];
  chapter_added: string | null;
  chapter_skipped?: string;
  comments_moved: SegmentCommentMove[];
  pending_edits_moved: number;
  tracks_added: string[];
  tracks: Record<string, string>;
  placement?: SegmentPlacement;
  /** The timeline this dry run read. An `InsertSegment` sent with it as
   * `expected_revision` is refused (`segment_timeline_changed`) if the timeline
   * changed since. */
  timeline_revision: string;
}

export const SEGMENT_INSERT_PREVIEW_KEYS = [
  "dry_run",
  "segment_id",
  "segment_version",
  "at",
  "duration_sec",
  "timeline_duration_before_sec",
  "timeline_duration_after_sec",
  "clips_moved",
  "clips_added",
  "clips_from_segment",
  "chapters_moved",
  "chapter_added",
  "chapter_skipped",
  "comments_moved",
  "pending_edits_moved",
  "tracks_added",
  "tracks",
  "placement",
  "timeline_revision",
] as const satisfies readonly (keyof SegmentInsertPreview)[];

const JSON_HEADERS = { "Content-Type": "application/json" };

export function isDamagedSegment(
  row: SegmentListRow,
): row is DamagedSegmentRow {
  return "damaged" in row && row.damaged === true;
}

export async function loadSegments(
  signal?: AbortSignal,
): Promise<SegmentListRow[]> {
  const res = await apiFetch(HOST_KEY, { host: "/api/segments" }, { signal });
  return (await res.json()) as SegmentListRow[];
}

export async function loadSegment(
  id: string,
  signal?: AbortSignal,
): Promise<SegmentRow> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/segments/${encodeURIComponent(id)}` },
    { signal },
  );
  return (await res.json()) as SegmentRow;
}

/** Which segments inserted into the episode at `path` have drifted from the library. */
export async function loadSegmentDrift(
  path: string,
  signal?: AbortSignal,
): Promise<SegmentDriftRow[]> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/segments/drift?path=${encodeURIComponent(path)}` },
    { signal },
  );
  return (await res.json()) as SegmentDriftRow[];
}

export function segmentInsertRefusal(
  error: unknown,
): SegmentInsertRefusal | null {
  if (!(error instanceof ApiError)) return null;
  return SEGMENT_INSERT_REFUSALS.find((code) => code === error.code) ?? null;
}

export function segmentSaveRefusal(error: unknown): SegmentSaveRefusal | null {
  if (!(error instanceof ApiError)) return null;
  return SEGMENT_SAVE_REFUSALS.find((code) => code === error.code) ?? null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string")
    : [];
}

function appliedInsert(value: unknown): SegmentInsertApplied {
  if (!isRecord(value) || value.operation !== "insert_segment")
    throw new Error("The insert reply is missing its result.");
  const { segment_id, segment_version, at, duration_sec, clip_count } = value;
  if (
    typeof segment_id !== "string" ||
    typeof segment_version !== "number" ||
    typeof at !== "number" ||
    typeof duration_sec !== "number" ||
    typeof clip_count !== "number"
  )
    throw new Error("The insert reply is malformed.");
  const total = value.timeline_duration_sec;
  const lanes = isRecord(value.tracks) ? value.tracks : {};
  return {
    operation: "insert_segment",
    affected_tracks: strings(value.affected_tracks),
    clip_count,
    timeline_duration_sec: typeof total === "number" ? total : null,
    segment_id,
    segment_version,
    at,
    duration_sec,
    tracks: Object.fromEntries(
      Object.entries(lanes).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    ),
    ...(value.placement === "own_lane"
      ? { placement: "own_lane" as const }
      : {}),
    ...(typeof value.chapter_added === "string"
      ? { chapter_added: value.chapter_added }
      : {}),
    ...(typeof value.chapter_skipped === "string"
      ? { chapter_skipped: value.chapter_skipped }
      : {}),
  };
}

export async function insertSegment(
  path: string,
  request: SegmentInsertRequest,
  opts?: Parameters<typeof submitDocumentCommand>[3],
): Promise<SegmentInsertOutcome> {
  const reply = await submitDocumentCommand(
    path,
    DocumentCommand.InsertSegment,
    { ...request },
    opts,
  );
  if (reply.queued === true) return { queued: true, historyHead: null };
  const payload = isRecord(reply.command) ? reply.command.payload : null;
  return {
    queued: false,
    applied: appliedInsert(isRecord(payload) ? payload.result : null),
    historyHead: replyHistoryHead(reply),
  };
}

export async function previewSegmentInsert(
  path: string,
  request: SegmentInsertRequest,
  signal?: AbortSignal,
): Promise<SegmentInsertPreview> {
  const params = new URLSearchParams({ path, at: String(request.at) });
  if (request.version !== undefined)
    params.set("version", String(request.version));
  if (request.placement !== undefined)
    params.set("placement", request.placement);
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/segments/${encodeURIComponent(request.segment_id)}/insert-preview?${params.toString()}`,
    },
    { signal },
  );
  const preview = (await res.json()) as SegmentInsertPreview | null;
  if (
    typeof preview?.timeline_revision !== "string" ||
    !preview.timeline_revision.trim()
  ) {
    throw new Error("The segment preview is missing its timeline revision.");
  }
  return preview;
}

export type SegmentUpdatePreview = SegmentUpdatePreviewResponse;

export async function previewSegmentUpdate(
  path: string,
  clipId: string,
  version: number,
  signal?: AbortSignal,
): Promise<SegmentUpdatePreview> {
  const params = new URLSearchParams({
    path,
    clip_id: clipId,
    version: String(version),
  });
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/segments/updates/preview?${params.toString()}` },
    { signal },
  );
  const preview = (await res.json()) as SegmentUpdatePreview | null;
  if (
    preview?.dry_run !== true ||
    preview.clip_id !== clipId ||
    preview.target_version !== version ||
    typeof preview.revision !== "string" ||
    !preview.revision.trim() ||
    !Number.isFinite(preview.timeline_start) ||
    !Number.isFinite(preview.duration_sec)
  ) {
    throw new Error("The selected clip's update preview was not returned.");
  }
  return preview;
}

export async function updateSegment(
  path: string,
  preview: SegmentUpdatePreview,
  opts?: Parameters<typeof submitDocumentCommand>[3],
): Promise<{ queued: boolean; historyHead: HistoryEntryId | null }> {
  const reply = await submitDocumentCommand(
    path,
    DocumentCommand.UpdateSegment,
    {
      clip_id: preview.clip_id,
      version: preview.target_version,
      expected_revision: preview.revision,
    },
    opts,
  );
  if (reply.queued === true) return { queued: true, historyHead: null };
  const payload = isRecord(reply.command) ? reply.command.payload : null;
  const result = isRecord(payload) ? payload.result : null;
  if (
    !isRecord(result) ||
    result.operation !== "update_segment" ||
    result.clip_id !== preview.clip_id ||
    result.target_version !== preview.target_version
  ) {
    throw new Error("The selected clip's update result was not returned.");
  }
  return { queued: false, historyHead: replyHistoryHead(reply) };
}

export async function saveSegment(
  request: SegmentSaveRequest,
  signal?: AbortSignal,
): Promise<SegmentSaveResult> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/segments" },
    {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify(request),
      signal,
    },
  );
  return (await res.json()) as SegmentSaveResult;
}

export async function removeSegment(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: `/api/segments/${encodeURIComponent(id)}` },
    { method: "DELETE", signal },
  );
}

/** The audio of one clip (the whole file; Studio previews one clip at a time). */
export function segmentAudioUrl(
  id: string,
  clip = 0,
  version?: number,
): string {
  const params = new URLSearchParams({ clip: String(clip) });
  if (version !== undefined) params.set("version", String(version));
  return withSessionTokenQuery(
    `/api/segments/${encodeURIComponent(id)}/audio?${params.toString()}`,
  );
}

const SEGMENT_IMPORT = "/api/segments/import";

/** Sends the file as the raw body, so the browser streams it; nothing is added to the library. */
export function previewSegmentImport(
  file: File,
  signal?: AbortSignal,
): Promise<SegmentImportPreview> {
  return stageBundle<SegmentImportPreview>(SEGMENT_IMPORT, file, signal);
}

export function commitSegmentImport(
  token: string,
  signal?: AbortSignal,
): Promise<SegmentSaveResult> {
  return commitStaged<SegmentSaveResult>(SEGMENT_IMPORT, token, signal);
}

export function cancelSegmentImport(token: string): Promise<void> {
  return cancelStaged(SEGMENT_IMPORT, token);
}

/** One clip of a waiting upload, for the preview's play button. */
export function stagedClipUrl(token: string, clip = 0): string {
  return withSessionTokenQuery(
    `/api/segments/import/${encodeURIComponent(token)}/audio?clip=${clip}`,
  );
}

const DISPOSITION_NAME = /filename="([A-Za-z0-9._-]+)"/;

/** The newest version as a `.sharecutseg` file, fetched whole so a phone can share it. */
export async function downloadSegmentFile(
  id: string,
  signal?: AbortSignal,
): Promise<SegmentFileDownload> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/segments/${encodeURIComponent(id)}/export` },
    { signal },
  );
  const named = DISPOSITION_NAME.exec(
    res.headers.get("content-disposition") ?? "",
  );
  return {
    blob: await res.blob(),
    filename: named?.[1] ?? `${id}.sharecutseg`,
  };
}
