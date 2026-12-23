import {
  type CameraSoundSyncResult,
  type CamerasImportResult,
  parseCameraSoundSync,
  parseCamerasImport,
  parseVideoCollectCounts,
  type StartVideoCollectOptions,
  type StartVideoImportOptions,
  type StartVideoSyncOptions,
  startVideoCollect,
  startVideoImport,
  startVideoSync,
  type VideoCollectCountsResponse,
} from "../api";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { runAnnouncedJob } from "../state/runAnnouncedJob";
import type { PipelineJobSnapshot } from "../types/pipeline";

/** Hundreds of gigabytes from a slow disk can take a day. */
const TIMEOUT_MS = 24 * 60 * 60 * 1000;

/** Follows a job on the camera files until it ends, also after the panel that started it closed. */
async function runVideoFilesJob<T>(
  projectPath: string,
  kind: "video_collect" | "video_sync" | "video_import",
  failLabel: string,
  start: (signal: AbortSignal) => Promise<PipelineJobSnapshot>,
  parse: (result: unknown) => T,
  summarize: (result: T) => string,
): Promise<T> {
  const { signal, dispose } = projectScopedSignal(projectPath);
  try {
    const job = await runAnnouncedJob(() => start(signal), {
      kind,
      signal,
      timeoutMs: TIMEOUT_MS,
      failLabel,
      summarizeResult: ({ result }) =>
        result ? { copy: summarize(parse(result)) } : null,
    });
    return parse(job.result);
  } finally {
    dispose();
  }
}

/** Copies the files of a confirmed plan. *summarize* says what it copied. */
export function runVideoCollect(
  options: Omit<StartVideoCollectOptions, "signal">,
  summarize: (result: VideoCollectCountsResponse) => string,
): Promise<VideoCollectCountsResponse> {
  return runVideoFilesJob(
    options.projectPath,
    "video_collect",
    "Collect media failed.",
    (signal) => startVideoCollect({ ...options, signal }),
    parseVideoCollectCounts,
    summarize,
  );
}

/** Imports a camera for each person. *summarize* says what came of them. */
export function runVideoImport(
  options: Omit<StartVideoImportOptions, "signal">,
  summarize: (result: CamerasImportResult) => string,
): Promise<CamerasImportResult> {
  return runVideoFilesJob(
    options.projectPath,
    "video_import",
    "Camera import failed.",
    (signal) => startVideoImport({ ...options, signal }),
    parseCamerasImport,
    summarize,
  );
}

/** Lines cameras up with the sound they follow. *summarize* says which ones. */
export function runVideoSync(
  options: Omit<StartVideoSyncOptions, "signal">,
  summarize: (result: CameraSoundSyncResult) => string,
): Promise<CameraSoundSyncResult> {
  return runVideoFilesJob(
    options.projectPath,
    "video_sync",
    "Camera sync failed.",
    (signal) => startVideoSync({ ...options, signal }),
    parseCameraSoundSync,
    summarize,
  );
}
