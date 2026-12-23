import {
  parseVideoCollectCounts,
  type StartVideoCollectOptions,
  startVideoCollect,
  type VideoCollectCountsResponse,
} from "../api";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { runAnnouncedJob } from "../state/runAnnouncedJob";

/** Hundreds of gigabytes from a slow disk can take a day. */
const COLLECT_TIMEOUT_MS = 24 * 60 * 60 * 1000;

/**
 * Copies the files of a confirmed plan, and follows the copy until it ends, also after the
 * panel that started it has closed. *summarize* says what it copied.
 */
export async function runVideoCollect(
  options: Omit<StartVideoCollectOptions, "signal">,
  summarize: (result: VideoCollectCountsResponse) => string,
): Promise<VideoCollectCountsResponse> {
  const { signal, dispose } = projectScopedSignal(options.projectPath);
  try {
    const job = await runAnnouncedJob(
      () => startVideoCollect({ ...options, signal }),
      {
        kind: "video_collect",
        signal,
        timeoutMs: COLLECT_TIMEOUT_MS,
        failLabel: "Collect media failed.",
        summarizeResult: ({ result }) =>
          result ? { copy: summarize(parseVideoCollectCounts(result)) } : null,
      },
    );
    return parseVideoCollectCounts(job.result);
  } finally {
    dispose();
  }
}
