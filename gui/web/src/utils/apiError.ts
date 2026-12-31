import type { PipelineJobSnapshot } from "../types/pipeline";
import { SHARED_AUDIO_UNAVAILABLE } from "./audioErrorLabel";
import { plainError } from "./plainError";
import { EPISODE_PROJECT_FILENAME } from "./projectFile";

export const PROJECT_WRITE_FAILED_CODE = "project_write_failed";
export const PROJECT_SAVED_WRITE_FAILED_CODE = "project_saved_write_failed";
export const ROOM_TONE_MEASURING_CODE = "room_tone_measuring";
export const TRANSCRIPT_REFINE_REQUIRED_CODE = "transcript_refine_required";

export const REFINE_GATE_GUI_MESSAGE =
  "The transcript isn't checked yet. Cut anyway, or check it first.";
export const SOURCE_RELEASED_CODE = "source_released";
/** A guest's fetch of freed originals that a job of their own link cancelled. */
export const SOURCE_CANCELLED_CODE = "source_cancelled";
export const SOURCE_RESTORING_CODE = "source_restoring";
export const SHARE_PAUSED_CODE = "share_paused";
const AUTHENTICATION_REQUIRED_CODE = "authentication_required";
export const FROZEN_REVIEW_VIEW_CODE = "frozen_review_view";
export const PAUSED_VIEW_UNAVAILABLE_CODE = "paused_review_view_unavailable";
export const PROXY_ARTIFACT_DAMAGED_CODE = "proxy_artifact_damaged";
export const CUT_SCOPE_CHANGED_CODE = "cut_scope_changed";
export const STALE_CLIP_CODES: ReadonlySet<string | null> = new Set([
  "clip_fade_changed",
  "clip_gain_changed",
  "clip_auto_reduction_changed",
]);
export const SEGMENT_TIMELINE_CHANGED_CODE = "segment_timeline_changed";
export const CLIENT_OUTDATED_CODE = "client_outdated";
export const CHAPTER_TITLE_REQUIRED_CODE = "chapter_title_required";
export const CHAPTER_TIME_TAKEN_CODE = "chapter_time_taken";
export const INVALID_CHAPTER_CODE = "invalid_chapter";

export const TRANSCRIPT_REFINE_PLAIN =
  "The transcript isn't checked yet. Check it, then try again.";

export const TRANSCRIPT_REFINE_REFUSAL =
  "This is blocked until transcript refinement is done. A host can review the transcript or waive it with a reason.";

/** The server refused an undo or redo because history moved past `expectedHeadId`. */
export const HISTORY_STALE_CODE = "history_stale";

/** The host kept a crop that is newer than the one an auto-frame worked out. */
export const CROP_CHANGED_CODE = "crop_changed";
export const isCropChanged = (failure: unknown): boolean =>
  failure instanceof ApiError && failure.code === CROP_CHANGED_CODE;

/** The camera that a new name was for has another name by now, or is another camera. */
export const CAMERA_NAME_CHANGED_CODE = "camera_name_changed";

/** An Undo or Redo the server declined in plain words; nothing changed and nothing needs attention. */
export const HISTORY_REFUSAL_CODES: ReadonlySet<string | null> = new Set([
  HISTORY_STALE_CODE,
  "nothing_to_undo",
  "nothing_to_redo",
  "nothing_of_yours_to_undo",
  "nothing_of_yours_to_redo",
  "history_job_running",
  "history_already_here",
  "history_step_missing",
  "snapshot_not_found",
  "snapshot_name_taken",
  "snapshot_name_invalid",
]);

const MODEL_NEEDED_CODE = "model_needed";

export type ModelNeeded = {
  id: string;
  variant: string | null;
  label: string;
  purpose: string;
  size: string;
  sizeBytes: number | null;
  state: string;
};

export class ApiError extends Error {
  readonly code: string | null;
  readonly status: number | null;
  readonly model: ModelNeeded | null;
  /** The parsed JSON body of the failed response, or null when it had none. */
  readonly body: unknown;
  /** Seconds from a `Retry-After` header in its whole-seconds form, else null. */
  readonly retryAfterSec: number | null;

  constructor(
    message: string,
    code: string | null,
    status: number | null = null,
    model: ModelNeeded | null = null,
    body: unknown = null,
    retryAfterSec: number | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.model = model;
    this.body = body;
    this.retryAfterSec = retryAfterSec;
  }
}

export function isRefineGate(error: unknown): boolean {
  return (
    error instanceof ApiError && error.code === TRANSCRIPT_REFINE_REQUIRED_CODE
  );
}

export function isChapterRefusal(err: unknown): err is ApiError {
  return (
    err instanceof ApiError &&
    (err.code === CHAPTER_TITLE_REQUIRED_CODE ||
      err.code === CHAPTER_TIME_TAKEN_CODE ||
      err.code === INVALID_CHAPTER_CODE)
  );
}

export function isModelNeeded(
  error: unknown,
): error is ApiError & { model: ModelNeeded } {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === MODEL_NEEDED_CODE &&
    error.model !== null
  );
}

export type ErrorMessageOptions = {
  guest?: boolean;
};

/** User-facing message for any thrown value, scrubbed through `plainError`. */
export function errorMessage(
  error: unknown,
  fallback?: string,
  options: ErrorMessageOptions = {},
): string {
  const raw =
    error instanceof ApiError
      ? refusalReason(error)
      : error instanceof Error
        ? error.message
        : (fallback ?? String(error));
  return plainError(raw, { guest: options.guest });
}

/**
 * What a refused command tells the host. Replace CLI steps and revision IDs
 * with the action the app offers.
 */
export function refusalReason(failure: ApiError): string {
  switch (failure.code) {
    case TRANSCRIPT_REFINE_REQUIRED_CODE:
      return TRANSCRIPT_REFINE_REFUSAL;
    case SEGMENT_TIMELINE_CHANGED_CODE:
      return "The timeline changed before the segment could be inserted. Open Insert segment and check a fresh preview.";
    default:
      return failure.message;
  }
}

/**
 * The server's plain words when a command could not write the project (disk full, folder not
 * writable): the server knows whether the project has it, so no "may have been applied" guess
 * is made.
 */
export function writeFailureReason(failure: ApiError): string | null {
  return failure.code === PROJECT_WRITE_FAILED_CODE ||
    failure.code === PROJECT_SAVED_WRITE_FAILED_CODE
    ? failure.message
    : null;
}

export const PROJECT_NOT_FOUND_CODE = "project_not_found";
export const PROJECT_FOLDER_MISSING_CODE = "project_folder_missing";
export const PROJECT_NOT_A_FOLDER_CODE = "project_not_a_folder";
export const PROJECT_OTHER_VERSION_CODE = "project_other_version";
export const PROJECT_UNREADABLE_CODE = "project_unreadable";
export const PROJECT_VERSION_NEWER_CODE = "project_version_newer";
export const PROJECT_VERSION_UNSUPPORTED_CODE = "project_version_unsupported";

export function projectUnavailableReason(
  failure: ApiError,
  guest: boolean,
): string | null {
  if (
    guest &&
    (failure.code === PROJECT_UNREADABLE_CODE ||
      failure.code === PROJECT_NOT_FOUND_CODE)
  ) {
    return "The project can't be saved right now. Ask the project owner to check it.";
  }
  if (failure.code === PROJECT_UNREADABLE_CODE) {
    return "The project file is damaged, so nothing can be saved. Restore it from a backup, or open a copy of the project.";
  }
  if (failure.code === PROJECT_NOT_FOUND_CODE) {
    return "The project file is missing, so nothing can be saved. Reopen the project from Home, or restore the file from a backup.";
  }
  return null;
}

/** The open error for a folder path that does not exist. */
export const FOLDER_NOT_FOUND =
  "Studio couldn't find that folder. Check the path, then try again.";

/** The open error for a path that is a file, not a folder. */
export const PATH_IS_FILE = `That path is a file, not a folder. Choose the folder that holds ${EPISODE_PROJECT_FILENAME}.`;

/** The open error for a second project file in a folder, such as a synced folder's conflicted copy. */
export const PATH_IS_OTHER_VERSION = `That file is another saved version of the episode. To open it, copy the whole folder in Finder or File Explorer, delete ${EPISODE_PROJECT_FILENAME} in the copy and give this file that name.`;

export const NOT_AN_EPISODE = `That folder has no ShareCut episode. Choose the folder that holds ${EPISODE_PROJECT_FILENAME}.`;

export function openPathFailure(error: unknown): string | undefined {
  if (!(error instanceof ApiError)) return undefined;
  if (error.code === PROJECT_FOLDER_MISSING_CODE) return FOLDER_NOT_FOUND;
  if (error.code === PROJECT_NOT_A_FOLDER_CODE) return PATH_IS_FILE;
  if (error.code === PROJECT_OTHER_VERSION_CODE) return PATH_IS_OTHER_VERSION;
  if (error.code === PROJECT_NOT_FOUND_CODE) return NOT_AN_EPISODE;
  return undefined;
}

/** An abort from an AbortSignal: a DOMException or any Error named "AbortError". */
export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

export function isServerTimeoutError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === "TimeoutError") {
    return true;
  }
  const message = errorMessage(error);
  return message.includes("The server didn't answer.");
}

export function isPublishedReviewUnavailable(error: ApiError): boolean {
  return (
    error.status === 409 && error.code === "frozen_review_view_unavailable"
  );
}

/** Preserve queued guest text while the host's published version is unavailable. */
export function isReviewVersionUnavailable(error: ApiError): boolean {
  return (
    isPublishedReviewUnavailable(error) ||
    (error.status === 404 && error.code === "review_version_not_found")
  );
}

/**
 * The host paused the link, or its sign-in ran out: nothing was written, and
 * the same edit goes through once that ends.
 */
export function isEditHeld(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === SHARE_PAUSED_CODE ||
      error.code === AUTHENTICATION_REQUIRED_CODE)
  );
}

/** Whether the same request may succeed later, including after a review version returns. */
export function isRetryLater(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.status === null) {
    return false;
  }
  return (
    error.status === 408 ||
    error.status === 429 ||
    error.status >= 500 ||
    isReviewVersionUnavailable(error)
  );
}

/** The project file on disk moved ahead of this tab's last loaded file stamp. */
export function isClientOutdated(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === CLIENT_OUTDATED_CODE
  );
}

/** A 4xx refusal that retrying the same request cannot resolve. */
export function isPermanentRejection(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status !== null &&
    error.status >= 400 &&
    error.status < 500 &&
    !isRetryLater(error) &&
    !isClientOutdated(error)
  );
}

const HOST_OFFLINE_MESSAGE =
  "This link isn't reachable right now. Ask the host to open ShareCut and try again.";

export function statusFallbackMessage(status: number): string {
  if (status === 401 || status === 403) {
    return "Sign in or check your access, then try again.";
  }
  if (status === 404) {
    return "That item isn't available right now. Refresh and try again.";
  }
  if (status === 408 || status === 504) {
    return "That took too long to answer. Try again in a moment.";
  }
  if (status === 409) {
    return "This changed while you were working. Refresh and try again.";
  }
  if (status === 413) {
    return "That upload is too large to send. Choose a smaller file and try again.";
  }
  if (status === 429) {
    return "Too many requests just now. Wait a moment and try again.";
  }
  if (status >= 500) {
    return "ShareCut couldn't complete that right now. Try again in a moment.";
  }
  return "That request couldn't be completed. Check what you entered and try again.";
}

// FastAPI nests ``{detail: {detail: msg}}``; deeper shapes are not ours.
const MAX_MESSAGE_DEPTH = 3;

/** Parse a failed fetch Response into a short user-facing message. */
export async function readApiError(res: Response): Promise<string> {
  const text = await res.text().catch(() => "");
  return guestSafeMessage(
    res,
    res.headers.get(ERROR_CODE_HEADER),
    parseFailureText(text, res.status).message,
  );
}

function parseFailureText(
  text: string,
  status: number,
): { message: string; body: unknown } {
  let message: string | null = null;
  let body: unknown = null;
  try {
    body = JSON.parse(text);
    if (body && typeof body === "object") {
      message = nestedApiMessage(body, MAX_MESSAGE_DEPTH);
    }
  } catch {}
  const display = message ?? text.trim();
  if (/host offline/i.test(display)) {
    return { message: HOST_OFFLINE_MESSAGE, body };
  }
  return { message: display || statusFallbackMessage(status), body };
}

function nestedApiMessage(value: unknown, depth: number): string | null {
  if (typeof value === "string") {
    return value.trim() || null;
  }
  if (depth <= 0 || !value || typeof value !== "object") {
    return null;
  }
  const record = value as Record<string, unknown>;
  return (
    nestedApiMessage(record.message, depth - 1) ??
    nestedApiMessage(record.detail, depth - 1)
  );
}

function pickModelNeeded(body: unknown): ModelNeeded | null {
  const top = asRecord(body);
  const model = asRecord(asRecord(top?.detail)?.model) ?? asRecord(top?.model);
  if (
    !model ||
    typeof model.id !== "string" ||
    typeof model.label !== "string" ||
    typeof model.size !== "string"
  ) {
    return null;
  }
  return {
    id: model.id,
    variant: typeof model.model === "string" ? model.model : null,
    label: model.label,
    purpose: typeof model.purpose === "string" ? model.purpose : "",
    size: model.size,
    sizeBytes:
      typeof model.size_bytes === "number" && Number.isFinite(model.size_bytes)
        ? model.size_bytes
        : null,
    state: typeof model.state === "string" ? model.state : "",
  };
}

/** The `model` object of a 409 body, as a failed job snapshot carries it. */
export function modelNeededFromPayload(raw: unknown): ModelNeeded | null {
  return pickModelNeeded({ model: raw });
}

/** The missing model a failed job snapshot names, or null for any other outcome. */
export function modelNeededOfJob(
  job: Pick<PipelineJobSnapshot, "status" | "error_code" | "error_model">,
): ModelNeeded | null {
  return job.status === "error" && job.error_code === MODEL_NEEDED_CODE
    ? modelNeededFromPayload(job.error_model)
    : null;
}

export function notDownloadedLine(model: ModelNeeded): string {
  return model.state === "update_needed"
    ? `${model.label} needs an update.`
    : `${model.label} is not downloaded.`;
}

/** What to show for a failed job: a missing model reads plainly, never as the CLI command its raw text carries. */
export function jobErrorText(job: PipelineJobSnapshot): string | null {
  const model = modelNeededOfJob(job);
  if (model) return notDownloadedLine(model);
  return job.error_code === TRANSCRIPT_REFINE_REQUIRED_CODE
    ? TRANSCRIPT_REFINE_PLAIN
    : job.error;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : null;
}

export const ERROR_CODE_HEADER = "X-Sharecut-Error-Code";

const SHARE_NOT_FOUND_CODE = "share_not_found";

/** The server's one answer for a link that is off, unknown or expired. */
export function isDeadLinkAnswer(
  status: number | null,
  code: string | null,
): boolean {
  return status === 404 && code === SHARE_NOT_FOUND_CODE;
}

/**
 * What a guest reads when a review route answers that its link is gone. True
 * whether the link is off (the page replaces the studio with its cover within
 * a moment) or the answer was a stray (trying again works).
 */
export const LINK_DOUBT_MESSAGE =
  "That didn't go through. Try again in a moment.";

const GUEST_AUDIO_MISSING_CODES: ReadonlySet<string | null> = new Set([
  "segment_source_missing",
  "stem_missing",
]);

/** True for a guest review route, never the host's own API routes. */
function isGuestReviewRoute(res: Response): boolean {
  if (!res.url) return false;
  return new URL(res.url, "http://localhost").pathname.startsWith(
    "/api/review/",
  );
}

function guestSafeMessage(
  res: Response,
  code: string | null,
  message: string,
): string {
  if (!isGuestReviewRoute(res)) return message;
  if (isDeadLinkAnswer(res.status, code)) return LINK_DOUBT_MESSAGE;
  if (GUEST_AUDIO_MISSING_CODES.has(code)) return SHARED_AUDIO_UNAVAILABLE;
  return message;
}

/** Preserve a stable server error code and HTTP status alongside its message. */
export async function readApiFailure(res: Response): Promise<ApiError> {
  const text = await res.text().catch(() => "");
  const parsed = parseFailureText(text, res.status);
  const { body } = parsed;
  const code = res.headers.get(ERROR_CODE_HEADER);
  const message = guestSafeMessage(res, code, parsed.message);
  const model =
    res.status === 409 && code === MODEL_NEEDED_CODE
      ? pickModelNeeded(body)
      : null;
  return new ApiError(
    message,
    code,
    res.status,
    model,
    body,
    retryAfterSeconds(res.headers.get("Retry-After")),
  );
}

/** The date form of the header is ignored: only a plain count of seconds is read. */
function retryAfterSeconds(header: string | null): number | null {
  return header !== null && /^\d+$/.test(header.trim())
    ? Number(header.trim())
    : null;
}

export function isFreedSourceFailure(error: unknown): boolean {
  return (
    isAbortError(error) ||
    (error instanceof ApiError &&
      (error.code === SOURCE_RELEASED_CODE ||
        error.code === SOURCE_CANCELLED_CODE))
  );
}
