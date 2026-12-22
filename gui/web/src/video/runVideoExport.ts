import {
  JobCancelledError,
  parseSocialClipRenderResponse,
  parseVideoRenderResponse,
  type RenderVideoExportOptions,
  type RenderVideoSocialClipOptions,
  type SocialVideoClipRenderResponse,
  startVideoExport,
  startVideoSocialClip,
  type VideoExportRenderResponse,
} from "../api";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { runAnnouncedJob } from "../state/runAnnouncedJob";
import type { PipelineJobSnapshot } from "../types/pipeline";

/** A long 4K episode can take hours. A render that stops answering ends the wait by itself. */
const RENDER_TIMEOUT_MS = 24 * 60 * 60 * 1000;

/** Follows the render until it ends, also after the panel that started it has closed. */
async function followRender(
  projectPath: string,
  start: (signal: AbortSignal) => Promise<PipelineJobSnapshot>,
  doneCopy: string,
): Promise<PipelineJobSnapshot> {
  const scope = projectScopedSignal(projectPath);
  try {
    return await runAnnouncedJob(() => start(scope.signal), {
      kind: "video_export",
      signal: scope.signal,
      timeoutMs: RENDER_TIMEOUT_MS,
      failLabel: "Video export failed.",
      summarizeResult: (done) => (done.result ? { copy: doneCopy } : null),
    });
  } catch (error) {
    // Cancelled after the file was written: the file counts.
    if (error instanceof JobCancelledError && error.job.result)
      return error.job;
    throw error;
  } finally {
    scope.dispose();
  }
}

type WithoutSignal<T> = Omit<T, "signal">;

export async function renderVideoExport(
  options: WithoutSignal<RenderVideoExportOptions>,
): Promise<VideoExportRenderResponse> {
  const job = await followRender(
    options.projectPath,
    (signal) => startVideoExport({ ...options, signal }),
    "Video exported.",
  );
  return parseVideoRenderResponse(job.result);
}

export async function renderVideoSocialClip(
  options: WithoutSignal<RenderVideoSocialClipOptions>,
): Promise<SocialVideoClipRenderResponse> {
  const job = await followRender(
    options.projectPath,
    (signal) => startVideoSocialClip({ ...options, signal }),
    "Social clip exported.",
  );
  return parseSocialClipRenderResponse(job.result);
}
