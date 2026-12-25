/**
 * Every line the Storage sheet says about a failure. Service messages name CLI
 * commands, so the sheet never shows them: it picks its own copy by code.
 */
import { ApiError } from "../utils/apiError";

export type ErrorContext = {
  bucket?: string | null;
  secretsFile?: string | null;
  /** The other episode whose copy holds the copy slot. */
  episode?: string | null;
  /** The refusal is for a change of bucket, away from `bucket`. */
  switching?: boolean;
};

export const GENERIC_FAILURE = "Couldn't finish that. Try again.";
export const SUMMARY_FAILED = "Couldn't read this episode's storage.";
export const UNSUPPORTED_STORAGE =
  "This episode asks for storage this version can't use. It works from this computer.";
export const KEYS_ELSEWHERE =
  "Connect or change buckets on the computer that runs ShareCut.";

type Line = string | ((context: ErrorContext) => string);

const bucketName = ({ bucket }: ErrorContext) => bucket || "the bucket";
const checkFailed: Line = (context) =>
  `Couldn't use ${bucketName(context)}. Check the endpoint, region, bucket and key.`;
const RENDER_STARTED =
  "Stopped because a render started. The other files are still here.";
const ANOTHER_COPY = "Another copy is running for this episode.";
const GET_BACK_FAILED =
  "Couldn't get every original back. Check your connection and try again.";

export const STORAGE_ERROR_COPY: Readonly<Record<string, Line>> = {
  job_running: "Wait for the current job to finish.",
  source_restoring: "Wait for the current job to finish.",
  source_released: GET_BACK_FAILED,
  storage_check_failed: checkFailed,
  storage_copy_elsewhere: ({ episode }) =>
    `A copy of ${episode || "another episode"} is running. Try again when it finishes.`,
  storage_hosted_unavailable: UNSUPPORTED_STORAGE,
  storage_job_running: "Wait for this to finish, or stop it.",
  storage_keys_local_only: KEYS_ELSEWHERE,
  storage_profile_changed: "The bucket changed. Try again.",
  storage_profile_exists: (context) =>
    `You already have a bucket called ${bucketName(context)}. Choose another name.`,
  storage_profile_in_use:
    "Originals are only in this bucket, so only its key can change.",
  storage_profile_invalid: "Check the bucket details and try again.",
  storage_profile_missing: (context) =>
    `This episode uses the bucket ${bucketName(context)}, which isn't connected on this computer.`,
  storage_profile_required: "Choose a bucket.",
  storage_profile_unknown: "That bucket isn't connected on this computer.",
  storage_profiles_unreadable:
    "ShareCut can't read the list of buckets on this computer.",
  storage_recording_open:
    "Copy after the take stops and guests leave the recording room.",
  storage_release_failed: GENERIC_FAILURE,
  storage_release_render_busy: RENDER_STARTED,
  storage_release_restoring: "Originals are being fetched. Try again shortly.",
  storage_released_sources: (context) =>
    context.switching
      ? `Some originals are only in ${bucketName(context)}. Connect it under that name and get them back first.`
      : "Some episodes have originals only in this bucket. Get them back first.",
  storage_secrets_not_private: ({ secretsFile }) =>
    `Other users on this computer can read your bucket keys, so ShareCut won't use them. Make ${secretsFile || "the key file"} private, then check again.`,
  storage_sync_running: ANOTHER_COPY,
  storage_sync_local: "This episode isn't using a bucket on this computer.",
  storage_vault_unavailable: UNSUPPORTED_STORAGE,
  storage_workspace_linked: UNSUPPORTED_STORAGE,
};

export function storageCodeCopy(
  code: string | null | undefined,
  context: ErrorContext = {},
): string {
  const line = code ? STORAGE_ERROR_COPY[code] : undefined;
  if (line === undefined) return GENERIC_FAILURE;
  return typeof line === "function" ? line(context) : line;
}

export function storageErrorCopy(
  error: unknown,
  context: ErrorContext = {},
): string {
  return storageCodeCopy(
    error instanceof ApiError ? error.code : null,
    context,
  );
}

/** The episodes a refused Remove names, from its `detail.projects`. */
export function holdingEpisodes(error: unknown): string[] {
  if (!(error instanceof ApiError)) return [];
  const detail = (error.body as { detail?: { projects?: unknown } } | null)
    ?.detail;
  return Array.isArray(detail?.projects)
    ? detail.projects.filter((p): p is string => typeof p === "string")
    : [];
}

const FILE_REASONS: Readonly<Record<string, string>> = {
  storage_sync_head_failed: "the bucket couldn't be reached",
  storage_sync_upload_failed: "the upload didn't finish",
  storage_sync_verify_failed: "the copy couldn't be checked",
  storage_sync_remote_mismatch: "the copy in the bucket doesn't match",
  storage_sync_remote_missing: "the copy is gone from the bucket",
  storage_sync_source_changed: "the file changed while copying",
  storage_sync_source_missing: "the file couldn't be read",
  storage_sync_source_outside_workspace: "it's outside the episode folder",
};

export function fileReason(code: string | null | undefined): string {
  return (code && FILE_REASONS[code]) || "it couldn't be copied";
}

export const JOB_OPEN = storageCodeCopy("storage_job_running");
