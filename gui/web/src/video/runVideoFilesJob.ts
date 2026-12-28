import {
  type CameraImportResult,
  type CameraSoundSyncResult,
  type CamerasImportResult,
  parseAutoFrameShots,
  parseCameraImport,
  parseCameraSoundSync,
  parseCamerasImport,
  parseFindMissing,
  parseVideoCollectCounts,
  type StartAutoFrameShotsOptions,
  type StartCameraImportOptions,
  type StartFindMissingOptions,
  type StartVideoCollectOptions,
  type StartVideoImportOptions,
  type StartVideoRelinkOptions,
  type StartVideoSyncOptions,
  startAutoFrameShots,
  startCameraImport,
  startFindMissing,
  startVideoCollect,
  startVideoImport,
  startVideoRelink,
  startVideoSync,
  type VideoCollectCountsResponse,
} from "../api";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { runAnnouncedJob } from "../state/runAnnouncedJob";
import type { AnnouncedJobKind } from "../state/types";
import type { PipelineJobSnapshot } from "../types/pipeline";

export type VideoFilesJobKind = Exclude<
  Extract<AnnouncedJobKind, `video_${string}`>,
  "video_export"
>;

/** Hundreds of gigabytes from a slow disk can take a day. */
const TIMEOUT_MS = 24 * 60 * 60 * 1000;

/** Follows a job on the camera files until it ends, also after the panel that started it closed. */
async function runVideoFilesJob<T>(
  projectPath: string,
  kind: VideoFilesJobKind,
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

/** Imports the files of one camera. *summarize* says what came of it. */
export function runCameraImport(
  options: Omit<StartCameraImportOptions, "signal">,
  summarize: (result: CameraImportResult) => string,
): Promise<CameraImportResult> {
  return runVideoFilesJob(
    options.projectPath,
    "video_import",
    "Camera import failed.",
    (signal) => startCameraImport({ ...options, signal }),
    parseCameraImport,
    summarize,
  );
}

/** Finds a camera file, or goes on with a changed one. *line* says so once it is done. */
export async function runVideoRelink(
  options: Omit<StartVideoRelinkOptions, "signal">,
  line: string,
): Promise<string> {
  return runVideoFilesJob(
    options.projectPath,
    "video_relink",
    "Couldn't check the camera file.",
    (signal) => startVideoRelink({ ...options, signal }),
    () => line,
    () => line,
  );
}

/** Finds every missing camera file. Answers a sentence for each thing to say. */
export function runFindMissing(
  options: Omit<StartFindMissingOptions, "signal">,
): Promise<readonly string[]> {
  return runVideoFilesJob(
    options.projectPath,
    "video_relink",
    "Couldn't look for the camera files.",
    (signal) => startFindMissing({ ...options, signal }),
    parseFindMissing,
    // The rest is about single files, which the panel shows.
    ([first = ""]) => first,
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

/** Frames every shot around its faces, and answers with what came of it. */
export function runAutoFrameShots(
  options: Omit<StartAutoFrameShotsOptions, "signal">,
): Promise<string> {
  return runVideoFilesJob(
    options.projectPath,
    "video_frame",
    "Couldn't auto-frame the shots.",
    (signal) => startAutoFrameShots({ ...options, signal }),
    parseAutoFrameShots,
    (line) => line,
  );
}
