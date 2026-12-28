import {
  JobCancelledError,
  parseSocialClipRenderResponse,
  parseSocialClipsRenderResponse,
  parseVideoRenderResponse,
  type RenderVideoExportOptions,
  type RenderVideoSocialClipOptions,
  type RenderVideoSocialClipsOptions,
  type SocialVideoClipRenderResponse,
  type SocialVideoClipsRenderResponse,
  startVideoExport,
  startVideoSocialClip,
  startVideoSocialClips,
  type VideoExportRenderResponse,
} from "../api";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { runAnnouncedJob } from "../state/runAnnouncedJob";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { exportedVideoAction } from "./exportedVideo";

/** A long 4K episode can take hours. A render that stops answering ends the wait by itself. */
const RENDER_TIMEOUT_MS = 24 * 60 * 60 * 1000;

/** Follows the render until it ends, also after the panel that started it has closed. */
async function followRender(
  projectPath: string,
  start: (signal: AbortSignal) => Promise<PipelineJobSnapshot>,
  done: (result: unknown) => {
    readonly copy: string;
    readonly files: readonly string[];
    readonly stopped?: boolean;
  },
): Promise<PipelineJobSnapshot> {
  const scope = projectScopedSignal(projectPath);
  try {
    return await runAnnouncedJob(() => start(scope.signal), {
      kind: "video_export",
      signal: scope.signal,
      timeoutMs: RENDER_TIMEOUT_MS,
      failLabel: "Video export failed.",
      summarizeResult: ({ result }) => {
        if (!result) return null;
        const { files, ...said } = done(result);
        const action = exportedVideoAction(projectPath, ...files);
        return { ...said, ...(action ? { action } : {}) };
      },
    });
  } catch (error) {
    // Cancelled after a file was written: the file counts.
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
    (result) => ({
      copy: "Video exported.",
      files: [parseVideoRenderResponse(result).output_relpath],
    }),
  );
  return parseVideoRenderResponse(job.result);
}

export async function renderVideoSocialClip(
  options: WithoutSignal<RenderVideoSocialClipOptions>,
): Promise<SocialVideoClipRenderResponse> {
  const job = await followRender(
    options.projectPath,
    (signal) => startVideoSocialClip({ ...options, signal }),
    (result) => ({
      copy: "Social clip exported.",
      files: [parseSocialClipRenderResponse(result).video_relpath],
    }),
  );
  return parseSocialClipRenderResponse(job.result);
}

export async function renderVideoSocialClips(
  options: WithoutSignal<RenderVideoSocialClipsOptions>,
): Promise<SocialVideoClipsRenderResponse> {
  const job = await followRender(
    options.projectPath,
    (signal) => startVideoSocialClips({ ...options, signal }),
    (result) => {
      const { summary, clips, cancelled } =
        parseSocialClipsRenderResponse(result);
      return {
        copy: summary,
        files: clips.map((clip) => clip.video_relpath),
        stopped: cancelled,
      };
    },
  );
  return parseSocialClipsRenderResponse(job.result);
}
